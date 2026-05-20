"""
scheduler.py — APScheduler provider-agnostic para tecnobot.

Gestiona la programación periódica de cada JobProvider registrado en REGISTRY.
Los jobs corren en threads con app context de Flask.
"""

import logging
import threading
from datetime import datetime, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore

log = logging.getLogger(__name__)

# Estado en memoria: True mientras corre un ciclo (evita ejecuciones paralelas)
_running: dict[str, bool] = {}
_scheduler: BackgroundScheduler = None
_app = None

# Lock global: solo un provider puede correr a la vez (protege la LLM local)
_global_lock = threading.Lock()


# ══════════════════════════════════════════════════════════════
#  Setup
# ══════════════════════════════════════════════════════════════

def create_scheduler(app) -> BackgroundScheduler:
    global _scheduler, _app, _running

    _app = app

    from providers import REGISTRY
    _running = {sid: False for sid in REGISTRY}

    _scheduler = BackgroundScheduler(
        jobstores={
            "default": SQLAlchemyJobStore(url="sqlite:///tecnobot_scheduler.db")
        },
        timezone="Europe/Madrid",
    )
    _scheduler.start()
    log.info("Scheduler iniciado.")
    return _scheduler


def get_scheduler() -> BackgroundScheduler:
    return _scheduler


# ══════════════════════════════════════════════════════════════
#  Gestión de jobs
# ══════════════════════════════════════════════════════════════

def schedule_provider(source_id: str, interval_minutes: int, replace: bool = True) -> None:
    """Programa (o reemplaza) el job periódico para source_id."""
    job_id = f"provider_{source_id}"

    if replace and _scheduler.get_job(job_id):
        _scheduler.remove_job(job_id)

    # run_provider_job es una función top-level → APScheduler puede serializarla por nombre
    _scheduler.add_job(
        func     = run_provider_job,
        trigger  = "interval",
        minutes  = interval_minutes,
        id       = job_id,
        kwargs   = {"source_id": source_id},
        replace_existing=True,
    )
    log.info(f"Programado {source_id} cada {interval_minutes} minutos.")


def pause_source(source_id: str) -> None:
    job = _scheduler.get_job(f"provider_{source_id}")
    if job:
        job.pause()
        log.info(f"Pausado: {source_id}")


def resume_source(source_id: str) -> None:
    job = _scheduler.get_job(f"provider_{source_id}")
    if job:
        job.resume()
        log.info(f"Reanudado: {source_id}")


def trigger_now(source_id: str) -> None:
    """Lanza una ejecución inmediata del provider en un thread separado."""
    t = threading.Thread(
        target=run_provider_job,
        kwargs={"source_id": source_id},
        name=f"trigger-{source_id}",
        daemon=True,
    )
    t.start()


def get_next_run(source_id: str) -> datetime | None:
    job = _scheduler.get_job(f"provider_{source_id}")
    if job and job.next_run_time:
        return job.next_run_time
    return None


# ══════════════════════════════════════════════════════════════
#  Restaurar jobs al arrancar
# ══════════════════════════════════════════════════════════════

def restore_scheduled_jobs(scheduler: BackgroundScheduler) -> None:
    """
    Lee los intervalos desde AppConfig y reprograma los providers.
    Elimina jobs huérfanos de providers desactivados.
    Llamar tras db.create_all() + init_default_config().
    """
    from providers import REGISTRY

    # Limpiar jobs de providers que ya no están en REGISTRY
    for job in scheduler.get_jobs():
        if job.id.startswith("provider_"):
            sid = job.id[len("provider_"):]
            if sid not in REGISTRY:
                scheduler.remove_job(job.id)
                log.info(f"Eliminado job huérfano: {job.id}")

    with _app.app_context():
        from models import AppConfig
        for source_id in REGISTRY:
            key      = f"{source_id}_interval_minutes"
            interval = AppConfig.get(key)
            if interval and int(interval) > 0:
                schedule_provider(source_id, int(interval))
                log.info(f"Restaurado job: {source_id} cada {interval} min")


# ══════════════════════════════════════════════════════════════
#  Job runner top-level (serializable por APScheduler)
# ══════════════════════════════════════════════════════════════

def run_provider_job(source_id: str) -> None:
    """
    Función top-level que APScheduler puede serializar por nombre de módulo.
    Ejecuta un ciclo completo del provider indicado con app context de Flask.
    """
    if _running.get(source_id):
        log.warning(f"Ciclo de {source_id} ya en curso, omitiendo.")
        return

    from app import make_log_callback

    # Esperar turno — solo un provider a la vez (protege la LLM local)
    if _global_lock.locked():
        make_log_callback(source_id)(f"En cola, esperando a que termine otro provider…", "INFO")
    _global_lock.acquire()

    _running[source_id] = True
    started = datetime.now(timezone.utc)

    from models import db, RunLog
    from providers import get_provider
    from config import get_config
    from app import socketio

    run_log = None

    try:
        with _app.app_context():
            run_log = RunLog(source=source_id, started_at=started)
            db.session.add(run_log)
            db.session.commit()

            try:
                provider     = get_provider(source_id)
                log_callback = make_log_callback(source_id)
                config       = get_config(source_id)

                stats = provider.run_once(
                    config       = config,
                    db_session   = db.session,
                    log_callback = log_callback,
                )

                run_log.finished_at   = datetime.now(timezone.utc)
                run_log.jobs_found    = stats.get("found", 0)
                run_log.jobs_notified = stats.get("notified", 0)
                run_log.jobs_applied  = stats.get("applied", 0)
                db.session.commit()

                socketio.emit("cycle_done", {"source": source_id, "stats": stats}, namespace="/")

            except Exception as e:
                log.error(f"Error en ciclo {source_id}: {e}", exc_info=True)
                if run_log:
                    run_log.finished_at = datetime.now(timezone.utc)
                    run_log.error       = str(e)
                    db.session.commit()
                make_log_callback(source_id)(f"Error fatal: {e}", "ERROR")

    finally:
        _running[source_id] = False
        _global_lock.release()
