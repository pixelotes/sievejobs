"""
providers/infojobs.py — Provider para InfoJobs

Scraping con curl_cffi (TLS fingerprint spoofing para bypasear Distil Shield).
Los datos se extraen de window.__INITIAL_PROPS__ (JSON embebido en el HTML).
No requiere API ni login.
"""

import json as _json
import logging
import random
import re
import time
from typing import Optional
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse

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
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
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

        search_url = config.get("infojobs_search_url", "")
        if not search_url:
            emit("infojobs_search_url no configurada", "WARNING")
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

        # ── 1. Scraping ────────────────────────────────────────────────────
        emit(f"Scrapeando: {search_url[:70]}…")
        try:
            jobs = _scrape_job_list(search_url, config, emit)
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
            if job.det_score < config.get("infojobs_det_skip_below", -3):
                job.skip_reason = "det_score"
                emit(f"  [{job.det_score:+d}] Descartado: {job.title}", "INFO")
            else:
                emit(f"  [{job.det_score:+d}] Pipeline: {job.title}")
                pipeline.append(job)

        if not pipeline:
            emit("Todas las ofertas filtradas en fase 1.")
            return stats

        # ── 3. LLM ──────────────────────────────────────────────────────────
        emit(f"LLM: {len(pipeline)} ofertas")
        model         = config.get("llm_model", "llama3.1:8b")
        from job_common import build_evaluation_prompt
        system_prompt = build_evaluation_prompt(config)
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

        # ── 4. Notificación + persistencia ──────────────────────────────────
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

            _persist(job, db_session, applied_log)

        emit(f"Ciclo completado — encontradas:{stats['found']} "
             f"notificadas:{stats['notified']} aplicadas:{stats['applied']}")
        return stats

    @classmethod
    def config_schema(cls) -> list[dict]:
        return [
            {
                "key":         "infojobs_search_url",
                "label":       "URL de búsqueda",
                "type":        "url",
                "default":     "",
                "section":     "InfoJobs",
                "description": (
                    "URL de la página de resultados de InfoJobs con los filtros aplicados. "
                    "Ejemplo: https://www.infojobs.net/ofertas-trabajo?keyword=ciberseguridad&..."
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
            {
                "key":         "infojobs_delay",
                "label":       "Delay entre páginas (seg)",
                "type":        "int",
                "default":     3,
                "section":     "InfoJobs",
            },
        ]


# ══════════════════════════════════════════════════════════════
#  Scraping con curl_cffi + __INITIAL_PROPS__
# ══════════════════════════════════════════════════════════════

def _set_page(url: str, page: int) -> str:
    """Reemplaza el parámetro page= en la URL."""
    parsed  = urlparse(url)
    qs      = parse_qs(parsed.query, keep_blank_values=True)
    qs["page"] = [str(page)]
    new_query = urlencode({k: v[0] for k, v in qs.items()})
    return urlunparse(parsed._replace(query=new_query))


def _extract_initial_props(html: str) -> Optional[dict]:
    """
    Extrae y parsea window.__INITIAL_PROPS__ del HTML.
    El patrón es: window.__INITIAL_PROPS__ = JSON.parse("...")
    donde el contenido entre comillas es un JSON string-encoded.
    """
    match = re.search(
        r'window\.__INITIAL_PROPS__\s*=\s*JSON\.parse\s*\(\s*"((?:[^"\\]|\\.)*)"\s*\)',
        html,
        re.DOTALL,
    )
    if not match:
        return None
    try:
        # Envolver en comillas y usar json.loads para desescapar correctamente
        # el contenido del string literal JS (maneja \", \\, \n, \uXXXX, etc.)
        raw = _json.loads('"' + match.group(1) + '"')
        return _json.loads(raw)
    except Exception as e:
        log.warning(f"Error parseando __INITIAL_PROPS__: {e}")
        return None


def _parse_offer(offer: dict) -> Optional[Job]:
    """Convierte un dict de oferta InfoJobs en un objeto Job."""
    code = offer.get("code", "")
    if not code:
        return None

    job_id  = f"ij-{code}"
    title   = offer.get("title", "Sin título") or "Sin título"
    company = offer.get("companyName", "") or "Empresa confidencial"
    city    = offer.get("city", "") or "España"
    url     = offer.get("link", "") or ""
    if url and not url.startswith("http"):
        url = f"https://www.infojobs.net{url}"

    description = offer.get("description", "") or ""

    # Tags: contrato, jornada, teletrabajo
    tags: list[str] = []
    if offer.get("contractType"):
        tags.append(str(offer["contractType"]))
    if offer.get("workday"):
        tags.append(str(offer["workday"]))
    telework = offer.get("teleworking", "") or ""
    if telework and telework not in ("NO_REMOTE", ""):
        tags.append(telework)

    date_str = offer.get("publishedAt", "") or ""
    # "2025-03-06T12:00:00Z" → "2025-03-06 12:00"
    date_str = re.sub(r"T(\d{2}:\d{2}):\d{2}.*", r" \1", date_str)

    return Job(
        job_id       = job_id,
        title        = title,
        company      = company,
        location     = city,
        url          = url,
        source       = "infojobs",
        tags         = tags,
        has_salary   = _detect_salary(offer),
        date_str     = date_str,
        preview_text = description[:1500],
    )


def _detect_salary(offer: dict) -> bool:
    content = (offer.get("description", "") or "") + " ".join(
        str(s) for s in (offer.get("states") or []) + (offer.get("upsellings") or [])
    )
    return bool(re.search(r"[\d.,]+\s*[€$£k]|salary|salario|sueldo", content, re.I))


def _scrape_job_list(search_url: str, config: dict, emit=None) -> list[Job]:
    jobs:  list[Job] = []
    delay: int       = config.get("infojobs_delay", 3)
    page:  int       = 1

    session = cffi_requests.Session()

    # Warm-up: visitar la home primero para establecer cookies de sesión.
    # Sin esto, el primer request a la búsqueda llega "en frío" y Distil lo bloquea.
    try:
        session.get("https://www.infojobs.net/", impersonate="chrome124", timeout=15)
        time.sleep(random.uniform(1.5, 3.5))
    except Exception as e:
        log.warning(f"Warm-up fallido (continuando de todas formas): {e}")

    while True:
        url = _set_page(search_url, page)
        if emit:
            emit(f"Scrapeando página {page}: {url[:80]}…")

        props = None
        for attempt in range(2):
            try:
                resp = session.get(url, impersonate="chrome124", timeout=20)
                resp.raise_for_status()
            except Exception as e:
                log.warning(f"Error HTTP página {page}: {e}")
                return jobs

            # Respuesta < 100 KB → página de challenge, no la real (~1 MB)
            if len(resp.text) < 100_000:
                if attempt == 0:
                    wait = random.uniform(15, 30)
                    if emit:
                        emit(f"  Challenge page ({len(resp.text)} B), reintentando en {wait:.0f}s…", "WARNING")
                    time.sleep(wait)
                    continue
                if emit:
                    emit("  Challenge page persistente, abortando paginación", "WARNING")
                return jobs

            props = _extract_initial_props(resp.text)
            break

        if props is None:
            log.warning(f"No se encontró __INITIAL_PROPS__ en página {page}")
            break

        offers = props.get("offers") or []
        if not offers:
            break

        count_before = len(jobs)
        for offer in offers:
            job = _parse_offer(offer)
            if job:
                jobs.append(job)

        added = len(jobs) - count_before
        if emit:
            emit(f"  {added} ofertas parseadas (página {page})")

        # Paginación: respetar totalPages del servidor
        navigation  = props.get("navigation") or {}
        total_pages = int(navigation.get("totalPages") or navigation.get("lastPage") or 1)
        if page >= total_pages:
            break

        page += 1
        time.sleep(delay + random.uniform(0, 5))

    return jobs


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
