"""
providers/michaelpage.py — Provider para Michael Page España

Fuente: scraping HTML con curl_cffi (Drupal Views, sin RSS).
Cada URL de búsqueda muestra todos los resultados en una sola página.
Estructura: div.job-tile.search-job-tile contiene título, ubicación,
salario, tipo de contrato y resumen.
"""

import logging
import random
import re
import time
from datetime import datetime, timezone

from curl_cffi import requests as cffi_req
from bs4 import BeautifulSoup
from openai import OpenAI

from job_common import Job, AppliedJobsLog, DeterministicScorer, evaluate_llm
from notifications import notify_job_if_new
from .base import JobProvider

log = logging.getLogger(__name__)

HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
}

BASE_URL = "https://www.michaelpage.es"


class MichaelPageProvider(JobProvider):
    source_id    = "michaelpage"
    display_name = "Michael Page"

    def run_once(self, config: dict, db_session=None, log_callback=None) -> dict:
        def emit(msg: str, level: str = "INFO"):
            log.info(msg) if level == "INFO" else log.warning(msg)
            if log_callback:
                log_callback(msg, level)

        stats = {"found": 0, "notified": 0, "applied": 0, "errors": 0}

        raw_urls = config.get("michaelpage_search_urls", "")
        if isinstance(raw_urls, list):
            search_urls = raw_urls
        else:
            search_urls = [u.strip() for u in raw_urls.splitlines() if u.strip()]

        if not search_urls:
            emit("michaelpage_search_urls no configuradas", "WARNING")
            return stats

        if db_session is not None:
            applied_log = None
        else:
            applied_log = AppliedJobsLog(config.get("applied_log_path", "applied_jobs.json"))

        scorer = DeterministicScorer(config)
        llm    = OpenAI(
            base_url=config.get("llm_base_url", "http://localhost:11434/v1"),
            api_key =config.get("llm_api_key",  "ollama"),
            timeout =120.0,
        )
        delay = config.get("michaelpage_delay", 3)

        # ── 1. Scrape HTML ──────────────────────────────────────────────────
        session = cffi_req.Session(impersonate="chrome124")
        all_jobs: list[Job] = []

        for url in search_urls:
            emit(f"Scraping: {url[:80]}…")
            try:
                jobs = _fetch_page(session, url)
                all_jobs.extend(jobs)
                emit(f"  {len(jobs)} ofertas")
            except Exception as e:
                emit(f"Error scraping: {e}", "ERROR")
                stats["errors"] += 1
            time.sleep(delay + random.uniform(2, 10))

        # Dedup por job_id
        seen: set[str] = set()
        unique = [j for j in all_jobs if not (j.job_id in seen or seen.add(j.job_id))]

        stats["found"] = len(unique)
        emit(f"Total únicas: {len(unique)} ofertas")
        if not unique:
            return stats

        # ── 2. Dedup histórico + Scorer ─────────────────────────────────────
        pipeline: list[Job] = []
        for job in unique:
            known = (
                _is_known_db(job.job_id, db_session)
                if db_session
                else applied_log.already_applied(job.job_id)
            )
            if known:
                continue

            job.det_score = scorer.score(job)
            if job.det_score < config.get("michaelpage_det_skip_below", -3):
                job.skip_reason = "det_score"
            else:
                emit(f"  [{job.det_score:+d}] Pipeline: {job.title}")
                pipeline.append(job)

        if not pipeline:
            emit("Todo filtrado en fase 1.")
            return stats

        # ── 3. LLM ──────────────────────────────────────────────────────────
        emit(f"LLM: {len(pipeline)} ofertas")
        model         = config.get("llm_model", "llama3.1:8b")
        from job_common import build_evaluation_prompt
        system_prompt = build_evaluation_prompt(config)
        notify_min    = config.get("michaelpage_notify_min_score", 5)

        for job in pipeline:
            score, go, reason = evaluate_llm(job, llm, system_prompt, model)
            job.final_score  = score
            job.final_go     = go
            job.final_reason = reason
            if not go or score < notify_min:
                job.skip_reason = "llm_skip"
            icon = "✅" if go else "❌"
            emit(f"  {icon} [{score}/10] {job.title[:48]} — {reason}")
            time.sleep(0.5)

        # ── 4. Notificación + persistencia ──────────────────────────────────
        for job in pipeline:
            if job.skip_reason:
                _persist(job, db_session, applied_log)
                continue
            if notify_job_if_new(job, config, db_session, applied_log):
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

            _persist(job, db_session, applied_log)

        emit(f"Ciclo completado — encontradas:{stats['found']} notificadas:{stats['notified']}")
        return stats

    @classmethod
    def config_schema(cls) -> list[dict]:
        return [
            {
                "key":         "michaelpage_search_urls",
                "label":       "URLs de búsqueda (una por línea)",
                "type":        "textarea",
                "default":     "",
                "section":     "Michael Page",
                "description": (
                    "URLs de búsqueda de Michael Page España. "
                    "Navega a michaelpage.es, filtra por categoría/sector "
                    "y copia la URL resultante. Ejemplo: "
                    "https://www.michaelpage.es/jobs/tecnología/information-technology/cio-it-director"
                ),
            },
            {
                "key":         "michaelpage_delay",
                "label":       "Delay entre requests (segundos)",
                "type":        "int",
                "default":     3,
                "section":     "Michael Page",
            },
            {
                "key":         "michaelpage_det_skip_below",
                "label":       "Descarte determinista (por debajo de)",
                "type":        "slider",
                "default":     -3,
                "section":     "Michael Page",
            },
            {
                "key":         "michaelpage_notify_min_score",
                "label":       "Score mínimo para notificar",
                "type":        "slider",
                "default":     5,
                "section":     "Michael Page",
            },
            {
                "key":         "michaelpage_interval_minutes",
                "label":       "Intervalo scheduler (minutos)",
                "type":        "int",
                "default":     360,
                "section":     "Michael Page",
            },
        ]


# ══════════════════════════════════════════════════════════════
#  HTML scraping
# ══════════════════════════════════════════════════════════════

def _fetch_page(session: cffi_req.Session, url: str) -> list[Job]:
    """Scrapes una página de resultados de Michael Page."""
    resp = session.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    tiles = soup.select("div.job-tile.search-job-tile")

    jobs: list[Job] = []
    for tile in tiles:
        # Título y URL
        title_link = tile.select_one("div.job-title h3 a")
        if not title_link:
            continue

        href  = title_link.get("href", "")
        title = title_link.get_text(strip=True)
        url   = href if href.startswith("http") else BASE_URL + href

        # ID desde la referencia en la URL: /ref/jn-XXXXXX-XXXXXXX
        m = re.search(r"/ref/(jn-[\w-]+)", href)
        job_id = f"mp-{m.group(1)}" if m else f"mp-{abs(hash(href))}"

        # Ubicación
        loc_el = tile.select_one("div.job-location")
        location = loc_el.get_text(strip=True) if loc_el else "España"

        # Salario
        sal_el = tile.select_one("div.job-salary")
        salary_text = sal_el.get_text(strip=True) if sal_el else ""

        # Tipo de contrato
        contract_el = tile.select_one("div.job-contract-type")
        contract = contract_el.get_text(strip=True) if contract_el else ""

        # Resumen
        summary_el = tile.select_one("div.job_advert__job-summary-text")
        summary = summary_el.get_text(strip=True) if summary_el else ""

        # Bullet points
        bullets_el = tile.select_one("div.job_advert__job-desc-bullet-points")
        bullets = bullets_el.get_text(" · ", strip=True) if bullets_el else ""

        preview = f"{summary}\n{bullets}".strip()
        if salary_text:
            preview = f"Salario: {salary_text}\nContrato: {contract}\n{preview}"

        has_sal = bool(salary_text)

        jobs.append(Job(
            job_id       = job_id,
            title        = title,
            company      = "Michael Page",  # no muestra empresa cliente
            location     = location,
            url          = url,
            source       = "michaelpage",
            tags         = [contract] if contract else [],
            has_salary   = has_sal,
            date_str     = datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            preview_text = preview[:1500],
        ))

    return jobs


def _is_known_db(job_id: str, db_session) -> bool:
    from models import ProcessedJob
    return ProcessedJob.is_known(job_id)


def _persist(job: Job, db_session, applied_log) -> None:
    if db_session is not None:
        from models import ProcessedJob
        ProcessedJob.mark(job)
    elif applied_log and (job.applied or job.notified):
        applied_log.mark_applied(job)
