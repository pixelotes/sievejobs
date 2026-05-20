"""
providers/linkedin.py — Provider para LinkedIn.

Fuente: RSS público de LinkedIn (sin login).
Notificación: Telegram via notifications.py.
Easy Apply: Playwright (opcional, desactivado por defecto).
"""

import logging
import random
import re
import time
from datetime import datetime, timezone
from typing import Optional

import feedparser
import requests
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
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
}


class LinkedInProvider(JobProvider):
    source_id    = "linkedin"
    display_name = "LinkedIn"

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

        # URLs de búsqueda: puede ser lista o string con una por línea
        raw_urls = config.get("linkedin_search_urls", "")
        if isinstance(raw_urls, list):
            search_urls = raw_urls
        else:
            search_urls = [u.strip() for u in raw_urls.splitlines() if u.strip()]

        if not search_urls:
            emit("linkedin_search_urls no configuradas", "WARNING")
            return stats

        dry_run  = config.get("dry_run", False)
        no_apply = config.get("no_apply", False)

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

        # ── 1. Fetch RSS ────────────────────────────────────────────────────
        all_jobs: list[Job] = []
        for url in search_urls:
            emit(f"Feed RSS: {url[:70]}…")
            try:
                jobs = _fetch_rss(url)
                all_jobs.extend(jobs)
            except Exception as e:
                emit(f"Error feed: {e}", "ERROR")
                stats["errors"] += 1
            time.sleep(2)

        # Deduplicar por job_id (puede aparecer en varios feeds)
        seen: set[str] = set()
        unique: list[Job] = []
        for j in all_jobs:
            if j.job_id not in seen:
                seen.add(j.job_id)
                unique.append(j)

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
                job.skip_reason = "ya_aplicado"
                continue

            job.det_score = scorer.score(job)
            if job.det_score < config.get("linkedin_det_skip_below", -3):
                job.skip_reason = "det_score"
            else:
                pipeline.append(job)

        if not pipeline:
            emit("Todo filtrado en fase 1.")
            return stats

        # ── 3. Evaluación LLM ───────────────────────────────────────────────
        emit(f"LLM: {len(pipeline)} ofertas")
        model         = config.get("llm_model", "llama3.1:8b")
        from job_common import build_evaluation_prompt
        system_prompt = build_evaluation_prompt(config)
        notify_min    = config.get("linkedin_notify_min_score", 5)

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

        # ── 4. Notificación Telegram ─────────────────────────────────────────
        for job in pipeline:
            if job.skip_reason:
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

            # ── 5. Easy Apply ────────────────────────────────────────────────
            apply_min = config.get("linkedin_apply_min_score", 7)
            if (
                not dry_run
                and not no_apply
                and job.is_easy_apply
                and (job.final_score or 0) >= apply_min
                and config.get("linkedin_easy_apply_enabled", False)
            ):
                applied = _easy_apply(job, config, emit)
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
                "key":         "linkedin_search_urls",
                "label":       "URLs de búsqueda RSS",
                "type":        "textarea",
                "default":     "",
                "section":     "LinkedIn",
                "description": "Una URL por línea (construye la URL en linkedin.com/jobs)",
            },
            {
                "key":         "linkedin_det_skip_below",
                "label":       "Descarte determinista (por debajo de)",
                "type":        "slider",
                "default":     -3,
                "section":     "LinkedIn",
            },
            {
                "key":         "linkedin_notify_min_score",
                "label":       "Score mínimo para notificar",
                "type":        "slider",
                "default":     5,
                "section":     "LinkedIn",
            },
            {
                "key":         "linkedin_apply_min_score",
                "label":       "Score mínimo para Easy Apply",
                "type":        "slider",
                "default":     7,
                "section":     "LinkedIn",
            },
            {
                "key":         "linkedin_interval_minutes",
                "label":       "Intervalo scheduler (minutos)",
                "type":        "int",
                "default":     120,
                "section":     "LinkedIn",
            },
            {
                "key":         "linkedin_jitter_minutes",
                "label":       "Jitter aleatorio (minutos)",
                "type":        "int",
                "default":     5,
                "section":     "LinkedIn",
            },
            {
                "key":         "linkedin_easy_apply_enabled",
                "label":       "Habilitar Easy Apply",
                "type":        "bool",
                "default":     False,
                "section":     "LinkedIn",
                "description": "⚠ Puede resultar en bans de cuenta. Úsalo bajo tu responsabilidad.",
            },
            {
                "key":         "linkedin_email",
                "label":       "Email (LinkedIn)",
                "type":        "text",
                "default":     "",
                "section":     "LinkedIn",
            },
            {
                "key":         "linkedin_password",
                "label":       "Contraseña (LinkedIn)",
                "type":        "password",
                "default":     "",
                "section":     "LinkedIn",
            },
            {
                "key":         "linkedin_easy_apply_cover_note",
                "label":       "Nota de presentación (Easy Apply)",
                "type":        "textarea",
                "default":     (
                    "Estoy muy interesado en esta posición. Tengo formación en ciberseguridad "
                    "y experiencia práctica en redes, Linux y seguridad de sistemas."
                ),
                "section":     "LinkedIn",
            },
        ]


# ══════════════════════════════════════════════════════════════
#  RSS parsing
# ══════════════════════════════════════════════════════════════

def _extract_linkedin_id(url: str) -> Optional[str]:
    match = re.search(r"/jobs/view/(\d+)", url)
    return f"li-{match.group(1)}" if match else None


def _fetch_rss(search_url: str) -> list[Job]:
    jobs: list[Job] = []
    feed = feedparser.parse(
        search_url,
        agent=HEADERS["User-Agent"],
        request_headers={"Accept-Language": HEADERS["Accept-Language"]},
    )

    if feed.bozo and not feed.entries:
        log.warning(f"Feed problemático o vacío: {search_url[:80]}")
        return []

    for entry in feed.entries:
        url    = getattr(entry, "link", "")
        job_id = _extract_linkedin_id(url)
        if not job_id:
            continue

        title   = getattr(entry, "title", "Sin título")
        summary = getattr(entry, "summary", "")

        company  = "Desconocida"
        location = "Sin especificar"
        author   = getattr(entry, "author", "")
        if "·" in author:
            parts    = author.split("·", 1)
            company  = parts[0].strip()
            location = parts[1].strip()
        elif author:
            company = author.strip()

        date_str = ""
        if hasattr(entry, "published_parsed") and entry.published_parsed:
            dt       = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
            date_str = dt.strftime("%Y-%m-%d %H:%M")

        is_easy = _detect_easy_apply(entry)
        has_sal = _detect_salary(entry)

        jobs.append(Job(
            job_id       = job_id,
            title        = title,
            company      = company,
            location     = location,
            url          = url,
            source       = "linkedin",
            is_easy_apply= is_easy,
            has_salary   = has_sal,
            date_str     = date_str,
            preview_text = summary[:1500] if summary else "",
        ))

    return jobs


def _detect_easy_apply(entry) -> bool:
    content = getattr(entry, "summary", "")
    if hasattr(entry, "content"):
        for c in entry.content:
            content += c.get("value", "")
    return "easy apply" in content.lower() or "aplicación sencilla" in content.lower()


def _detect_salary(entry) -> bool:
    import re as _re
    content = getattr(entry, "summary", "") + getattr(entry, "title", "")
    return bool(_re.search(r"[\d.,]+\s*[€$£k]|salary|salario|sueldo", content, _re.I))


# ══════════════════════════════════════════════════════════════
#  Easy Apply vía Playwright
# ══════════════════════════════════════════════════════════════

def _easy_apply(job: Job, config: dict, emit) -> bool:
    try:
        from playwright.sync_api import sync_playwright
        session_file = "linkedin_session.json"
        import json
        from pathlib import Path

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx     = browser.new_context(user_agent=HEADERS["User-Agent"], locale="es-ES")
            page    = ctx.new_page()

            # Login con sesión guardada si existe
            page.goto("https://www.linkedin.com", wait_until="networkidle")
            if Path(session_file).exists():
                cookies = json.loads(Path(session_file).read_text())
                page.context.add_cookies(cookies)
                page.reload(wait_until="networkidle")

            if "feed" not in page.url:
                page.goto("https://www.linkedin.com/login", wait_until="networkidle")
                page.fill("input#username", config.get("linkedin_email", ""))
                page.fill("input#password", config.get("linkedin_password", ""))
                page.click("button[type='submit']")
                page.wait_for_load_state("networkidle")
                Path(session_file).write_text(json.dumps(page.context.cookies(), indent=2))

            # Easy Apply
            page.goto(job.url, wait_until="networkidle", timeout=30_000)
            time.sleep(random.uniform(1.5, 3.5))

            easy_btn = page.locator(
                "button.jobs-apply-button, "
                "button:has-text('Easy Apply'), "
                "button:has-text('Solicitud sencilla')"
            ).first
            if not easy_btn.is_visible():
                ctx.close(); browser.close()
                return False

            easy_btn.click()
            page.wait_for_load_state("networkidle", timeout=10_000)

            cover_note = config.get("linkedin_easy_apply_cover_note", "")
            for _ in range(5):
                time.sleep(random.uniform(0.8, 2.0))
                cover_ta = page.locator(
                    "textarea[id*='cover'], textarea[name*='cover']"
                ).first
                if cover_ta.is_visible() and cover_note:
                    cover_ta.fill(cover_note)

                submit_btn = page.locator(
                    "button:has-text('Enviar solicitud'), "
                    "button:has-text('Submit application')"
                ).first
                next_btn = page.locator(
                    "button:has-text('Siguiente'), button:has-text('Next'), "
                    "button:has-text('Revisar'), button:has-text('Review')"
                ).first

                if submit_btn.is_visible():
                    submit_btn.click()
                    page.wait_for_load_state("networkidle", timeout=10_000)
                    break
                elif next_btn.is_visible():
                    next_btn.click()
                else:
                    break

            body = page.content().lower()
            ok   = any(kw in body for kw in [
                "solicitud enviada", "application submitted",
                "you've applied", "ya has solicitado",
            ])
            ctx.close()
            browser.close()
            return ok

    except Exception as e:
        emit(f"Error Easy Apply '{job.title}': {e}", "ERROR")
        return False


# ══════════════════════════════════════════════════════════════
#  Helpers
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
