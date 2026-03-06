"""
providers/infojobs.py — Provider para InfoJobs.

Fuente: RSS público de InfoJobs (sin login requerido).
Notificación: Telegram via notifications.py.
"""

import logging
import re
import time
from datetime import datetime, timezone
from typing import Optional

import feedparser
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


class InfoJobsProvider(JobProvider):
    source_id    = "infojobs"
    display_name = "InfoJobs"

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

        raw_urls = config.get("infojobs_feed_urls", "")
        if isinstance(raw_urls, list):
            search_urls = raw_urls
        else:
            search_urls = [u.strip() for u in raw_urls.splitlines() if u.strip()]

        if not search_urls:
            emit("infojobs_feed_urls no configuradas", "WARNING")
            return stats

        if db_session is not None:
            applied_log = None
        else:
            applied_log = AppliedJobsLog(config.get("applied_log_path", "applied_jobs.json"))

        scorer = DeterministicScorer()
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
                jobs = _fetch_rss(url, emit=emit)
                all_jobs.extend(jobs)
                emit(f"  {len(jobs)} entradas en el feed")
            except Exception as e:
                emit(f"Error feed: {e}", "ERROR")
                stats["errors"] += 1
            time.sleep(2)

        # Deduplicar por job_id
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
            if job.det_score < config.get("infojobs_det_skip_below", -3):
                job.skip_reason = "det_score"
            else:
                pipeline.append(job)

        if not pipeline:
            emit("Todo filtrado en fase 1.")
            return stats

        # ── 3. Evaluación LLM ───────────────────────────────────────────────
        emit(f"LLM: {len(pipeline)} ofertas")
        model         = config.get("llm_model", "llama3.1:8b")
        system_prompt = config.get("evaluation_prompt", "")
        notify_min    = config.get("infojobs_notify_min_score", 5)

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

            _persist(job, db_session, applied_log)

        emit(f"Ciclo completado — encontradas:{stats['found']} "
             f"notificadas:{stats['notified']} aplicadas:{stats['applied']}")
        return stats

    @classmethod
    def config_schema(cls) -> list[dict]:
        return [
            {
                "key":         "infojobs_feed_urls",
                "label":       "URLs de feed RSS",
                "type":        "textarea",
                "default":     "",
                "section":     "InfoJobs",
                "description": (
                    "Una URL por línea. Construye búsquedas en infojobs.net "
                    "y copia la URL del RSS resultante."
                ),
            },
            {
                "key":         "infojobs_det_skip_below",
                "label":       "Descarte determinista (por debajo de)",
                "type":        "slider",
                "default":     -3,
                "section":     "InfoJobs",
            },
            {
                "key":         "infojobs_notify_min_score",
                "label":       "Score mínimo para notificar",
                "type":        "slider",
                "default":     5,
                "section":     "InfoJobs",
            },
            {
                "key":         "infojobs_interval_minutes",
                "label":       "Intervalo scheduler (minutos)",
                "type":        "int",
                "default":     120,
                "section":     "InfoJobs",
            },
        ]


# ══════════════════════════════════════════════════════════════
#  RSS parsing
# ══════════════════════════════════════════════════════════════

def _extract_infojobs_id(url: str, entry) -> Optional[str]:
    """Extrae ID único de InfoJobs. Primero intenta la URL, luego el guid."""
    match = re.search(r"/of-([a-f0-9]{16,})", url, re.I)
    if match:
        return f"ij-{match.group(1).lower()}"
    # Fallback: guid del entry
    guid = getattr(entry, "id", "") or getattr(entry, "guid", "")
    if guid:
        # Extraer la parte final de la URL guid si es una URL
        m = re.search(r"/of-([a-f0-9]{16,})", guid, re.I)
        if m:
            return f"ij-{m.group(1).lower()}"
        # Usar guid directamente (hash)
        slug = re.sub(r"[^a-zA-Z0-9]", "", guid)[-24:]
        if slug:
            return f"ij-{slug}"
    return None


def _extract_location(entry) -> str:
    """Intenta extraer la localización del summary HTML o del título."""
    summary = getattr(entry, "summary", "") or ""
    # Buscar patrón típico de InfoJobs: "en Madrid", "en Barcelona (España)"
    match = re.search(
        r"\ben\s+([A-ZÁÉÍÓÚÑ][A-Za-záéíóúñÁÉÍÓÚÑ\s\-]+?)(?:\s*[\(\,<]|$)",
        summary,
    )
    if match:
        return match.group(1).strip()
    return "España"


def _extract_company(entry) -> str:
    """Extrae el nombre de empresa del entry."""
    author = ""
    if hasattr(entry, "author_detail") and entry.author_detail:
        author = getattr(entry.author_detail, "name", "")
    if not author:
        author = getattr(entry, "author", "")
    return author.strip() or "Empresa confidencial"


def _fetch_rss(feed_url: str, emit=None) -> list[Job]:
    def _warn(msg: str):
        if emit:
            emit(msg, "WARNING")
        else:
            log.warning(msg)

    import requests as _req
    try:
        resp = _req.get(feed_url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            _warn(f"HTTP {resp.status_code} al obtener el feed: {feed_url[:70]}")
            return []
        feed_content = resp.text
    except Exception as e:
        _warn(f"Error de red al obtener el feed: {e}")
        return []

    jobs: list[Job] = []
    feed = feedparser.parse(feed_content)

    if feed.bozo and not feed.entries:
        _warn(f"Feed vacío o formato inesperado: {feed_url[:70]}")

    for entry in feed.entries:
        url    = getattr(entry, "link", "")
        job_id = _extract_infojobs_id(url, entry)
        if not job_id:
            log.debug(f"Sin ID para entrada: {url}")
            continue

        title   = getattr(entry, "title", "Sin título")
        summary = getattr(entry, "summary", "")
        company = _extract_company(entry)
        location = _extract_location(entry)

        # Tags desde las categorías del RSS
        tags: list[str] = []
        if hasattr(entry, "tags"):
            tags = [t.get("term", "") for t in entry.tags if t.get("term")]

        date_str = ""
        if hasattr(entry, "published_parsed") and entry.published_parsed:
            dt       = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
            date_str = dt.strftime("%Y-%m-%d %H:%M")

        has_sal = _detect_salary(entry)

        jobs.append(Job(
            job_id       = job_id,
            title        = title,
            company      = company,
            location     = location,
            url          = url,
            source       = "infojobs",
            tags         = tags,
            has_salary   = has_sal,
            date_str     = date_str,
            preview_text = summary[:1500] if summary else "",
        ))

    return jobs


def _detect_salary(entry) -> bool:
    content = getattr(entry, "summary", "") + getattr(entry, "title", "")
    return bool(re.search(r"[\d.,]+\s*[€$£k]|salary|salario|sueldo", content, re.I))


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
