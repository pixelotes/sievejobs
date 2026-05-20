"""
models.py — SQLAlchemy models para tecnobot
Sustituye applied_jobs.json con tres tablas:
  - ProcessedJob: historial de ofertas procesadas
  - AppConfig:    configuración clave-valor (JSON-serializada)
  - RunLog:       log de ejecuciones del scheduler
"""

import json
from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


# ══════════════════════════════════════════════════════════════
#  ProcessedJob
# ══════════════════════════════════════════════════════════════
class ProcessedJob(db.Model):
    __tablename__ = "processed_jobs"

    id           = db.Column(db.Integer, primary_key=True, autoincrement=True)
    job_id       = db.Column(db.String(64), unique=True, index=True, nullable=False)
    title        = db.Column(db.String(256))
    company      = db.Column(db.String(128))
    location     = db.Column(db.String(128))
    url          = db.Column(db.String(512))
    source       = db.Column(db.String(32), index=True)   # source_id del provider
    det_score    = db.Column(db.Integer, nullable=True)
    llm_score    = db.Column(db.Integer, nullable=True)
    applied      = db.Column(db.Boolean, default=False)
    notified     = db.Column(db.Boolean, default=False)
    easy_apply   = db.Column(db.Boolean, default=False)
    skip_reason  = db.Column(db.String(64), nullable=True)
    llm_reason   = db.Column(db.String(512), nullable=True)
    full_desc    = db.Column(db.Text, nullable=True)
    processed_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    # ── Métodos de clase ───────────────────────────────────────

    @classmethod
    def is_known(cls, job_id: str) -> bool:
        return db.session.query(
            cls.query.filter_by(job_id=job_id).exists()
        ).scalar()

    @classmethod
    def mark(cls, job, notified: bool = False, applied: bool = False) -> "ProcessedJob":
        """Crea o actualiza el registro desde un objeto Job."""
        record = cls.query.filter_by(job_id=job.job_id).first()
        if record is None:
            record = cls(job_id=job.job_id)
            db.session.add(record)

        record.title       = job.title
        record.company     = job.company
        record.location    = job.location
        record.url         = job.url
        record.source      = job.source
        record.det_score   = job.det_score or None
        record.llm_score   = getattr(job, "final_score", None)
        record.applied     = job.applied or applied
        record.notified    = getattr(job, "notified", False) or notified
        record.easy_apply  = getattr(job, "is_easy_apply", False)
        record.skip_reason = job.skip_reason or None
        record.llm_reason  = getattr(job, "final_reason", None) or None
        record.full_desc   = (getattr(job, "full_desc", None) or None)

        db.session.commit()
        return record

    @classmethod
    def recent(cls, hours: int = 24, source: str = None):
        """Ofertas procesadas en las últimas N horas, más recientes primero."""
        from datetime import timedelta
        cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
        q = cls.query.filter(cls.processed_at >= cutoff)
        if source:
            q = q.filter_by(source=source)
        return q.order_by(cls.processed_at.desc()).all()


# ══════════════════════════════════════════════════════════════
#  AppConfig
# ══════════════════════════════════════════════════════════════
class AppConfig(db.Model):
    __tablename__ = "app_config"

    key        = db.Column(db.String(128), primary_key=True)
    value      = db.Column(db.Text, nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    @classmethod
    def get(cls, key: str, default=None):
        record = cls.query.get(key)
        if record is None:
            return default
        try:
            return json.loads(record.value)
        except (json.JSONDecodeError, TypeError):
            return record.value

    @classmethod
    def set(cls, key: str, value) -> None:
        record = cls.query.get(key)
        if record is None:
            record = cls(key=key)
            db.session.add(record)
        record.value      = json.dumps(value, ensure_ascii=False)
        record.updated_at = datetime.now(timezone.utc)
        db.session.commit()

    @classmethod
    def get_all(cls) -> dict:
        return {r.key: json.loads(r.value) for r in cls.query.all()}


# ══════════════════════════════════════════════════════════════
#  RunLog
# ══════════════════════════════════════════════════════════════
class RunLog(db.Model):
    __tablename__ = "run_logs"

    id             = db.Column(db.Integer, primary_key=True, autoincrement=True)
    source         = db.Column(db.String(32), index=True)
    started_at     = db.Column(db.DateTime)
    finished_at    = db.Column(db.DateTime, nullable=True)
    jobs_found     = db.Column(db.Integer, default=0)
    jobs_notified  = db.Column(db.Integer, default=0)
    jobs_applied   = db.Column(db.Integer, default=0)
    error          = db.Column(db.Text, nullable=True)


# ══════════════════════════════════════════════════════════════
#  GeneratedCV
# ══════════════════════════════════════════════════════════════
class GeneratedCV(db.Model):
    __tablename__ = "generated_cvs"

    id                    = db.Column(db.Integer, primary_key=True, autoincrement=True)
    job_id                = db.Column(
                              db.String(64),
                              db.ForeignKey("processed_jobs.job_id"),
                              unique=True, nullable=False, index=True,
                            )
    cv_markdown           = db.Column(db.Text, nullable=True)
    cover_letter_markdown = db.Column(db.Text, nullable=True)
    generated_at          = db.Column(
                              db.DateTime,
                              default=lambda: datetime.now(timezone.utc),
                            )
    error                 = db.Column(db.Text, nullable=True)

    job = db.relationship(
        "ProcessedJob",
        backref=db.backref("cv", uselist=False, lazy="joined"),
    )
