"""
notifications.py — Notificaciones Telegram centralizadas con deduplicación.

Importado por todos los providers. Garantiza que cada oferta genera
como máximo un aviso Telegram, independientemente de cuántas veces o desde
qué provider se procese.

Modos:
  - Web (db_session provisto): dedup via ProcessedJob.notified en SQLite.
  - CLI (db_session=None):     dedup via AppliedJobsLog JSON (fallback).
"""

import logging

import requests

from job_common import Job, AppliedJobsLog

log = logging.getLogger(__name__)


# ══════════════════════════════════════════════════════════════
#  API pública
# ══════════════════════════════════════════════════════════════

def notify_job_if_new(
    job: Job,
    config: dict,
    db_session=None,
    applied_log: AppliedJobsLog = None,
) -> bool:
    """
    Envía notificación Telegram solo si la oferta no ha sido notificada antes.

    Devuelve True si se envió la notificación.
    """
    if db_session is not None:
        return _notify_db(job, config, db_session)
    else:
        return _notify_json(job, config, applied_log)


def send_telegram(job: Job, config: dict) -> bool:
    """Envía el mensaje Telegram. No comprueba dedup."""
    token   = config.get("telegram_token", "")
    chat_id = config.get("telegram_chat_id", "")

    if not token or not chat_id or token == "TU_BOT_TOKEN_AQUI":
        log.debug("Telegram no configurado, omitiendo envío.")
        return False

    easy_badge   = "⚡ Easy Apply" if getattr(job, "is_easy_apply", False) else ""
    salary_badge = "💰 Salario indicado" if getattr(job, "has_salary", False) else ""
    badges       = " · ".join(filter(None, [easy_badge, salary_badge]))

    score = getattr(job, "final_score", None) or getattr(job, "llm_score", "?")
    reason = getattr(job, "final_reason", "") or getattr(job, "llm_reason", "")

    msg = (
        f"🔔 *Nueva oferta — {job.source.capitalize()}*\n\n"
        f"*{job.title}*\n"
        f"🏢 {job.company}\n"
        f"📍 {job.location}\n"
        f"⭐ Score: {score}/10\n"
        f"🤖 _{reason}_\n"
        + (f"\n{badges}\n" if badges else "")
        + f"\n🔗 [Ver oferta]({job.url})"
    )

    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id":    chat_id,
                "text":       msg,
                "parse_mode": "Markdown",
                "disable_web_page_preview": False,
            },
            timeout=10,
        )
        if resp.status_code != 200:
            log.warning(f"Telegram error {resp.status_code}: {resp.text[:200]}")
            return False
        return True

    except Exception as e:
        log.error(f"Error Telegram: {e}")
        return False


def send_telegram_test(config: dict) -> bool:
    """Envía un mensaje de prueba. Usado desde la UI de configuración."""
    token   = str(config.get("telegram_token", "")).strip()
    chat_id = str(config.get("telegram_chat_id", "")).strip()

    log.info(f"Telegram test: token={'***' + token[-6:] if len(token) > 6 else '(vacío)'}, chat_id={chat_id}")

    if not token or not chat_id:
        log.warning("Telegram test: token o chat_id vacío")
        return False

    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id":    chat_id,
                "text":       "✅ *tecnobot* — Conexión Telegram funcionando correctamente.",
                "parse_mode": "Markdown",
            },
            timeout=10,
        )
        log.info(f"Telegram test response: {resp.status_code} — {resp.text[:300]}")
        return resp.status_code == 200
    except Exception as e:
        log.error(f"Error Telegram test: {e}")
        return False


# ══════════════════════════════════════════════════════════════
#  Implementaciones de dedup
# ══════════════════════════════════════════════════════════════

def _notify_db(job: Job, config: dict, db_session) -> bool:
    """Dedup via SQLite (modo web)."""
    from models import ProcessedJob

    record = ProcessedJob.query.filter_by(job_id=job.job_id).first()
    if record and record.notified:
        log.debug(f"Ya notificado (DB): {job.job_id}")
        return False

    ok = send_telegram(job, config)
    if ok:
        job.notified = True
        ProcessedJob.mark(job, notified=True)
        log.info(f"Notificado por Telegram: {job.job_id} — {job.title}")
    return ok


def _notify_json(job: Job, config: dict, applied_log: AppliedJobsLog = None) -> bool:
    """Dedup via JSON (modo CLI)."""
    if applied_log and applied_log.already_applied(job.job_id):
        log.debug(f"Ya notificado (JSON): {job.job_id}")
        return False

    ok = send_telegram(job, config)
    if ok:
        job.notified = True
        if applied_log:
            applied_log.mark_applied(job)
        log.info(f"Notificado por Telegram: {job.job_id} — {job.title}")
    return ok
