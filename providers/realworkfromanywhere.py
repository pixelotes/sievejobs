"""
providers/realworkfromanywhere.py — Provider para RealWorkFromAnywhere

Fuente: feed RSS público.
Título en formato "Job Title at Company". Campo author = empresa.
Sin campo location explícito (siempre remote).
"""

import logging
import re
import time
from datetime import datetime, timezone

import feedparser
import requests as _req
from openai import OpenAI

from job_common import Job, AppliedJobsLog, DeterministicScorer, evaluate_llm
from notifications import notify_job_if_new
from .base import JobProvider

log = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}

DEFAULT_FEED = "https://www.realworkfromanywhere.com/rss.xml"


class RealWorkFromAnywhereProvider(JobProvider):
    source_id    = "realworkfromanywhere"
    display_name = "RealWorkFromAnywhere"

    def run_once(self, config: dict, db_session=None, log_callback=None) -> dict:
        def emit(msg: str, level: str = "INFO"):
            log.info(msg) if level == "INFO" else log.warning(msg)
            if log_callback:
                log_callback(msg, level)

        stats = {"found": 0, "notified": 0, "applied": 0, "errors": 0}

        raw_urls = config.get("realworkfromanywhere_feed_urls", "")
        if isinstance(raw_urls, list):
            feed_urls = raw_urls
        else:
            feed_urls = [u.strip() for u in raw_urls.splitlines() if u.strip()]

        if not feed_urls:
            emit("realworkfromanywhere_feed_urls no configuradas", "WARNING")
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

        # ── 1. Fetch RSS ────────────────────────────────────────────────────
        all_jobs: list[Job] = []
        for url in feed_urls:
            emit(f"Feed RSS: {url[:70]}…")
            try:
                jobs = _fetch_rss(url)
                all_jobs.extend(jobs)
                emit(f"  {len(jobs)} entradas")
            except Exception as e:
                emit(f"Error feed: {e}", "ERROR")
                stats["errors"] += 1
            time.sleep(2)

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
            if job.det_score < config.get("realworkfromanywhere_det_skip_below", -3):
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
        notify_min    = config.get("realworkfromanywhere_notify_min_score", 5)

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
                "key":         "realworkfromanywhere_feed_urls",
                "label":       "URLs de feed RSS (una por línea)",
                "type":        "textarea",
                "default":     DEFAULT_FEED,
                "section":     "RealWorkFromAnywhere",
                "description": "Feed RSS de RealWorkFromAnywhere.",
            },
            {
                "key":         "realworkfromanywhere_det_skip_below",
                "label":       "Descarte determinista (por debajo de)",
                "type":        "slider",
                "default":     -3,
                "section":     "RealWorkFromAnywhere",
            },
            {
                "key":         "realworkfromanywhere_notify_min_score",
                "label":       "Score mínimo para notificar",
                "type":        "slider",
                "default":     5,
                "section":     "RealWorkFromAnywhere",
            },
            {
                "key":         "realworkfromanywhere_interval_minutes",
                "label":       "Intervalo scheduler (minutos)",
                "type":        "int",
                "default":     180,
                "section":     "RealWorkFromAnywhere",
            },
        ]


# ══════════════════════════════════════════════════════════════
#  RSS parsing
# ══════════════════════════════════════════════════════════════

def _fetch_rss(feed_url: str) -> list[Job]:
    resp = _req.get(feed_url, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    feed = feedparser.parse(resp.text)

    jobs: list[Job] = []
    for entry in feed.entries:
        link = entry.get("link", "").strip()
        if not link:
            continue

        # ID numérico al final de la URL: .../job-slug-5345
        m = re.search(r"-(\d+)$", link)
        job_id = f"rwfa-{m.group(1)}" if m else f"rwfa-{abs(hash(link))}"

        # Título: "Job Title at Company"
        raw_title = (entry.get("title") or "").strip()
        author    = (entry.get("author") or "").strip()

        if " at " in raw_title:
            title, company = raw_title.rsplit(" at ", 1)
        else:
            title   = raw_title
            company = author or "Desconocida"

        # Si tenemos author y no pudimos splitear, preferir author
        if author:
            company = author

        summary = entry.get("summary", "") or ""
        tags    = [t.get("term", "") for t in (entry.get("tags") or []) if t.get("term")]

        date_str = ""
        if entry.get("published_parsed"):
            dt       = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
            date_str = dt.strftime("%Y-%m-%d %H:%M")

        has_sal = bool(re.search(r"[\d.,]+\s*[€$£k]|salary|salario|sueldo", summary, re.I))

        jobs.append(Job(
            job_id       = job_id,
            title        = title.strip(),
            company      = company.strip(),
            location     = "Remote (Worldwide)",
            url          = link,
            source       = "realworkfromanywhere",
            tags         = tags,
            has_salary   = has_sal,
            date_str     = date_str,
            preview_text = summary[:1500],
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
