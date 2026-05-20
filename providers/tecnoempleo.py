"""
providers/tecnoempleo.py — Provider para Tecnoempleo.com

Pipeline de 3 capas:
  [1] DeterministicScorer  → descarta sin LLM
  [2] LLM preview          → evalúa con resumen del listado
  [3] LLM detalle          → re-evalúa con descripción completa

HTTP con curl_cffi para mejor evasión de bot detection (TLS fingerprint spoofing).
"""

import logging
import random
import re
import time
from typing import Optional

from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests
from openai import OpenAI

from job_common import Job, AppliedJobsLog, DeterministicScorer, evaluate_llm
from notifications import notify_job_if_new
from .base import JobProvider

log = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "es-ES,es;q=0.9",
}


class TecnoempleoProvider(JobProvider):
    source_id    = "tecnoempleo"
    display_name = "Tecnoempleo"

    # ── Interfaz JobProvider ────────────────────────────────────────────────────

    def run_once(
        self,
        config: dict,
        db_session=None,
        log_callback=None,
    ) -> dict:
        def emit(msg: str, level: str = "INFO"):
            log.info(msg) if level == "INFO" else log.warning(msg)
            if log_callback:
                log_callback(msg, level)

        stats = {"found": 0, "notified": 0, "applied": 0, "errors": 0}

        search_url = config.get("tecnoempleo_search_url", "")
        if not search_url:
            emit("search_url no configurada", "WARNING")
            return stats

        dry_run   = config.get("dry_run", False)
        no_detail = config.get("no_detail", False)

        # Persistencia
        if db_session is not None:
            applied_log = None   # usará ProcessedJob
        else:
            applied_log = AppliedJobsLog(config.get("applied_log_path", "applied_jobs.json"))

        scorer = DeterministicScorer(config)
        llm    = OpenAI(
            base_url=config.get("llm_base_url", "http://localhost:11434/v1"),
            api_key =config.get("llm_api_key",  "ollama"),
            timeout =120.0,
        )

        # ── 1. Scraping ────────────────────────────────────────────────────
        emit(f"Scrapeando: {search_url}")
        try:
            jobs = _scrape_job_list(search_url, config)
        except Exception as e:
            emit(f"Error scraping: {e}", "ERROR")
            stats["errors"] += 1
            return stats

        stats["found"] = len(jobs)
        emit(f"Encontradas: {len(jobs)} ofertas")

        if not jobs:
            return stats

        # ── 2. Dedup + Scorer determinista ──────────────────────────────────
        pipeline = []
        for job in jobs:
            known = (
                _is_known_db(job.job_id, db_session)
                if db_session
                else applied_log.already_applied(job.job_id)
            )
            if known:
                job.skip_reason = "ya_aplicado"
                continue

            job.det_score = scorer.score(job)
            if job.det_score < config.get("tecnoempleo_det_skip_below", -3):
                job.skip_reason = "det_score"
                emit(f"  [{job.det_score:+d}] Descartado: {job.title}", "INFO")
            else:
                emit(f"  [{job.det_score:+d}] Pipeline: {job.title}")
                pipeline.append(job)

        if not pipeline:
            emit("Todas las ofertas filtradas en fase 1.")
            return stats

        # ── 3. LLM preview ──────────────────────────────────────────────────
        emit(f"LLM preview: {len(pipeline)} ofertas")
        model         = config.get("llm_model", "llama3.1:8b")
        from job_common import build_evaluation_prompt
        system_prompt = build_evaluation_prompt(config)

        for job in pipeline:
            score, go, reason = evaluate_llm(job, llm, system_prompt, model)
            job.preview_score  = score
            job.preview_go     = go
            job.preview_reason = reason
            icon = "✅" if go else "❌"
            emit(f"  {icon} [{score}/10] {job.title[:48]} — {reason}")
            time.sleep(1)

        # ── 4. LLM detalle ──────────────────────────────────────────────────
        preview_min = config.get("tecnoempleo_preview_min_score", 4)
        for_detail  = [j for j in pipeline if (j.preview_score or 0) >= preview_min]

        if not no_detail and for_detail:
            emit(f"LLM detalle: {len(for_detail)} candidatas")
            delay = config.get("tecnoempleo_delay", 4)
            for job in for_detail:
                _scrape_job_detail(job)
                time.sleep(delay + random.uniform(0, 4))
                score, go, reason = evaluate_llm(job, llm, system_prompt, model,
                                                 use_full_desc=True)
                job.final_score  = score
                job.final_go     = go
                job.final_reason = reason
                icon = "✅" if go else "❌"
                emit(f"  {icon} [{score}/10] {job.title[:48]} — {reason}")
                time.sleep(1)
        else:
            for job in pipeline:
                job.final_score  = job.preview_score
                job.final_go     = job.preview_go
                job.final_reason = job.preview_reason

        for job in pipeline:
            if job.final_score is None:
                job.skip_reason = "preview"

        # ── 5. Notificación + persistencia ──────────────────────────────────
        apply_min = config.get("tecnoempleo_apply_min_score", 7)
        for job in pipeline:
            if not job.final_go or job.skip_reason:
                _persist(job, db_session, applied_log)
                continue

            notified = notify_job_if_new(job, config, db_session, applied_log)
            if notified:
                stats["notified"] += 1

            # ── CV auto-generation ───────────────────────────────────────────
            if (
                config.get("cv_generation_enabled", False)
                and db_session is not None
                and (job.final_score or 0) >= config.get("cv_auto_generate_min_score", 9)
                and not job.skip_reason
            ):
                from cv_generator import generate_and_store
                generate_and_store(job, config, db_session=db_session, emit=emit)

            # Auto-apply vía Playwright (si configurado y no dry_run)
            if (
                not dry_run
                and job.final_go
                and (job.final_score or 0) >= apply_min
                and config.get("tecnoempleo_apply_enabled", False)
            ):
                applied = _apply_playwright(job, config, emit)
                if applied:
                    job.applied = True
                    stats["applied"] += 1

            _persist(job, db_session, applied_log)

        emit(f"Ciclo completado — encontradas:{stats['found']} "
             f"notificadas:{stats['notified']} aplicadas:{stats['applied']}")
        return stats

    @classmethod
    def config_schema(cls) -> list[dict]:
        return [
            {
                "key":         "tecnoempleo_search_url",
                "label":       "URL de búsqueda",
                "type":        "url",
                "default":     "",
                "section":     "Tecnoempleo",
                "description": "URL de resultados con los filtros aplicados",
            },
            {
                "key":         "tecnoempleo_det_skip_below",
                "label":       "Descarte determinista (por debajo de)",
                "type":        "slider",
                "default":     -3,
                "section":     "Tecnoempleo",
                "description": "Score mínimo para pasar a la LLM",
            },
            {
                "key":         "tecnoempleo_preview_min_score",
                "label":       "Score mínimo LLM preview",
                "type":        "slider",
                "default":     4,
                "section":     "Tecnoempleo",
            },
            {
                "key":         "tecnoempleo_apply_min_score",
                "label":       "Score mínimo para aplicar",
                "type":        "slider",
                "default":     7,
                "section":     "Tecnoempleo",
            },
            {
                "key":         "tecnoempleo_delay",
                "label":       "Delay entre peticiones (seg)",
                "type":        "int",
                "default":     4,
                "section":     "Tecnoempleo",
            },
            {
                "key":         "tecnoempleo_apply_enabled",
                "label":       "Habilitar auto-apply",
                "type":        "bool",
                "default":     False,
                "section":     "Tecnoempleo",
            },
            {
                "key":         "tecnoempleo_email",
                "label":       "Email (Tecnoempleo)",
                "type":        "text",
                "default":     "",
                "section":     "Tecnoempleo",
            },
            {
                "key":         "tecnoempleo_password",
                "label":       "Contraseña (Tecnoempleo)",
                "type":        "password",
                "default":     "",
                "section":     "Tecnoempleo",
            },
            {
                "key":         "tecnoempleo_interval_minutes",
                "label":       "Intervalo scheduler (minutos)",
                "type":        "int",
                "default":     360,
                "section":     "Tecnoempleo",
            },
        ]


# ══════════════════════════════════════════════════════════════
#  Scraping con curl_cffi
# ══════════════════════════════════════════════════════════════

def _extract_job_id(url: str) -> Optional[str]:
    match = re.search(r"(rf-[a-f0-9]+)$", url)
    return match.group(1) if match else None


def _scrape_job_list(search_url: str, config: dict) -> list[Job]:
    jobs: list[Job] = []
    page_url: Optional[str] = search_url
    delay = config.get("tecnoempleo_delay", 4)

    while page_url:
        log.info(f"Scrapeando página: {page_url}")
        resp = cffi_requests.get(
            page_url,
            headers=HEADERS,
            impersonate="chrome124",
            timeout=15,
        )
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        for card in soup.select("div.p-3.border.rounded.mb-3.bg-white"):
            link_el = card.select_one("h3.fs-5 a.font-weight-bold.text-cyan-700")
            if not link_el:
                continue
            url    = link_el["href"]
            job_id = _extract_job_id(url)
            if not job_id:
                continue

            company_el  = card.select_one("a.text-primary.link-muted")
            location_el = card.select_one("div.col-12.col-lg-3.text-gray-700 b")
            date_el     = card.select_one("div.col-12.col-lg-3.text-gray-700")
            date_str    = date_el.get_text(separator="|", strip=True).split("|")[0] if date_el else ""
            preview_el  = card.select_one("span.hidden-md-down")
            tags        = [t.get_text(strip=True) for t in card.select("span.badge.bg-gray-500")]
            is_urgent   = bool(card.select_one("span.badge-success"))
            has_salary  = any("€" in t.get_text() for t in card.select("div.col-12.col-lg-3"))

            preview_parts = []
            if preview_el:
                preview_parts.append(preview_el.get_text(separator=" ", strip=True))
            if tags:
                preview_parts.append(f"Tecnologías: {', '.join(tags)}")

            jobs.append(Job(
                job_id       = job_id,
                title        = link_el.get_text(strip=True),
                company      = company_el.get_text(strip=True) if company_el else "Desconocida",
                location     = location_el.get_text(strip=True) if location_el else "Sin especificar",
                url          = url,
                source       = "tecnoempleo",
                tags         = tags,
                is_urgent    = is_urgent,
                has_salary   = has_salary,
                date_str     = date_str.strip(),
                preview_text = " | ".join(preview_parts),
            ))

        next_btn = soup.select_one("a[rel='next']")
        if next_btn and next_btn.get("href"):
            href     = next_btn["href"]
            page_url = href if href.startswith("http") else f"https://www.tecnoempleo.com{href}"
            time.sleep(delay + random.uniform(0, 4))
        else:
            page_url = None

    return jobs


def _scrape_job_detail(job: Job) -> None:
    try:
        resp = cffi_requests.get(
            job.url,
            headers=HEADERS,
            impersonate="chrome124",
            timeout=15,
        )
        resp.raise_for_status()
        soup    = BeautifulSoup(resp.text, "html.parser")
        desc_el = soup.select_one(
            "div.descripcion, div#job-description, section.oferta-detalle, div.job-desc"
        )
        job.full_desc = (
            desc_el.get_text(separator="\n", strip=True)
            if desc_el
            else "(selector de detalle pendiente de ajuste)"
        )
    except Exception as e:
        log.warning(f"Error detalle '{job.title}': {e}")
        job.full_desc = f"(error: {e})"


# ══════════════════════════════════════════════════════════════
#  Auto-apply vía Playwright
# ══════════════════════════════════════════════════════════════

def _apply_playwright(job: Job, config: dict, emit) -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page    = browser.new_page()

            # Login
            page.goto("https://www.tecnoempleo.com/demanda-trabajo-informatica.php",
                      wait_until="networkidle")
            page.fill("input[name='email'], input[type='email']",
                      config.get("tecnoempleo_email", ""))
            page.fill("input[name='password'], input[type='password']",
                      config.get("tecnoempleo_password", ""))
            page.click("button[type='submit'], input[type='submit']")
            page.wait_for_load_state("networkidle")

            # Aplicar
            page.goto(job.url, wait_until="networkidle", timeout=30_000)
            btn = page.locator(
                "a:has-text('Inscribirme'), a:has-text('Inscribirse'), "
                "button:has-text('Inscribirme'), button:has-text('Inscribirse')"
            ).first
            btn.click()
            page.wait_for_load_state("networkidle", timeout=10_000)

            body = page.content().lower()
            ok   = any(kw in body for kw in [
                "inscrito", "candidatura enviada", "solicitud enviada", "ya estás inscrito"
            ])
            browser.close()
            return ok
    except Exception as e:
        emit(f"Error apply Playwright '{job.title}': {e}", "ERROR")
        return False


# ══════════════════════════════════════════════════════════════
#  Helpers internos
# ══════════════════════════════════════════════════════════════

def _is_known_db(job_id: str, db_session) -> bool:
    from models import ProcessedJob
    return ProcessedJob.is_known(job_id)


def _persist(job: Job, db_session, applied_log) -> None:
    if db_session is not None:
        from models import ProcessedJob
        ProcessedJob.mark(job)
    elif applied_log and (job.applied or job.notified):
        applied_log.mark_applied(job)
