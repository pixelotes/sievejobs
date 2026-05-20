"""
app.py — Flask application factory para tecnobot
"""

import os
from datetime import datetime, timezone

import json as _json

from flask import Flask, render_template, request, redirect, url_for, jsonify, flash
from flask_socketio import SocketIO

from models import db, AppConfig, ProcessedJob, RunLog, GeneratedCV

# ── Instancias globales ────────────────────────────────────────────────────────
socketio = SocketIO(cors_allowed_origins="*", async_mode="threading")


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
        "DATABASE_URL", "sqlite:///tecnobot.db"
    )
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-tecnobot")

    db.init_app(app)
    socketio.init_app(app)

    with app.app_context():
        _register_routes(app)

    return app


# ── Helpers ────────────────────────────────────────────────────────────────────

def make_log_callback(source: str):
    """Devuelve un callback que emite log_line via SocketIO."""
    def callback(msg: str, level: str = "INFO"):
        socketio.emit("log_line", {
            "source": source,
            "level":  level,
            "msg":    msg,
            "ts":     datetime.now(timezone.utc).isoformat(),
        }, namespace="/")
    return callback


def _register_routes(app: Flask) -> None:
    from providers import REGISTRY
    from scheduler import get_scheduler, trigger_now, pause_source, resume_source, get_next_run
    from config import get_config

    # ── Dashboard ──────────────────────────────────────────────────────────────
    @app.route("/")
    def dashboard():
        from scheduler import _running
        recent_jobs = ProcessedJob.recent(hours=24)
        last_runs   = RunLog.query.order_by(RunLog.started_at.desc()).limit(5).all()

        provider_stats = {}
        for sid in REGISTRY:
            provider_stats[sid] = {
                "display_name": REGISTRY[sid].display_name,
                "next_run":     get_next_run(sid),
                "running":      _running.get(sid, False),
                "paused":       _is_paused(sid),
                "total":        ProcessedJob.query.filter_by(source=sid).count(),
                "today_found":    len([j for j in recent_jobs if j.source == sid]),
                "today_notified": len([j for j in recent_jobs if j.source == sid and j.notified]),
                "today_applied":  len([j for j in recent_jobs if j.source == sid and j.applied]),
            }

        today_totals = {
            "found":    len(recent_jobs),
            "notified": sum(1 for j in recent_jobs if j.notified),
            "applied":  sum(1 for j in recent_jobs if j.applied),
            "total":    ProcessedJob.query.count(),
        }

        return render_template(
            "dashboard.html",
            provider_stats=provider_stats,
            today=today_totals,
            last_runs=last_runs,
            recent_jobs=ProcessedJob.recent(hours=24)[:10],
        )

    # ── Ofertas ────────────────────────────────────────────────────────────────
    @app.route("/jobs")
    def jobs():
        source   = request.args.get("source",   "all")
        status   = request.args.get("status",   "all")
        q        = request.args.get("q",        "").strip()
        min_det  = request.args.get("min_det",  "").strip()
        min_llm  = request.args.get("min_llm",  "").strip()
        location = request.args.get("location", "all")
        sort     = request.args.get("sort",     "date")
        order    = request.args.get("order",    "desc")
        page     = request.args.get("page",     1, type=int)

        _sort_cols = {
            "title":    ProcessedJob.title,
            "company":  ProcessedJob.company,
            "location": ProcessedJob.location,
            "det":      ProcessedJob.det_score,
            "llm":      ProcessedJob.llm_score,
            "date":     ProcessedJob.processed_at,
        }
        sort_col = _sort_cols.get(sort, ProcessedJob.processed_at)

        query = ProcessedJob.query
        if source != "all":
            query = query.filter_by(source=source)
        if status == "applied":
            query = query.filter_by(applied=True)
        elif status == "notified":
            query = query.filter_by(notified=True, applied=False)
        elif status == "skipped":
            query = query.filter(ProcessedJob.skip_reason.isnot(None))
        if q:
            like = f"%{q}%"
            query = query.filter(
                db.or_(ProcessedJob.title.ilike(like), ProcessedJob.company.ilike(like))
            )
        if min_det != "":
            try:
                query = query.filter(ProcessedJob.det_score >= int(min_det))
            except ValueError:
                min_det = ""
        if min_llm != "":
            try:
                query = query.filter(ProcessedJob.llm_score >= int(min_llm))
            except ValueError:
                min_llm = ""
        if location != "all":
            query = query.filter_by(location=location)

        sort_expr = sort_col.asc() if order == "asc" else sort_col.desc()
        pagination = query.order_by(sort_expr).paginate(
            page=page, per_page=20, error_out=False
        )

        # Valores únicos de ubicación para el dropdown
        locations = sorted({
            r[0] for r in db.session.query(ProcessedJob.location).all()
            if r[0] and r[0].strip()
        })

        # Query string base (sin page/sort/order) para los enlaces de cabecera
        base_qs = (
            f"source={source}&status={status}&q={q}"
            f"&min_det={min_det}&min_llm={min_llm}&location={location}"
        )

        return render_template(
            "jobs.html",
            pagination=pagination,
            sources=list(REGISTRY.keys()),
            locations=locations,
            current_source=source,
            current_status=status,
            current_q=q,
            current_min_det=min_det,
            current_min_llm=min_llm,
            current_location=location,
            current_sort=sort,
            current_order=order,
            base_qs=base_qs,
        )

    # ── Configuración ──────────────────────────────────────────────────────────
    @app.route("/config", methods=["GET"])
    def config_view():
        schemas = {}
        for sid, cls in REGISTRY.items():
            schemas[sid] = cls.config_schema()
        current = AppConfig.get_all()
        return render_template("config.html", schemas=schemas, current=current,
                               saved=request.args.get("saved"))

    @app.route("/config", methods=["POST"])
    def config_save():
        schemas = {}
        for sid, cls in REGISTRY.items():
            schemas[sid] = cls.config_schema()

        errors = []
        for sid, fields in schemas.items():
            for field in fields:
                key   = field["key"]
                ftype = field["type"]
                raw   = request.form.get(key, "").strip()

                if ftype == "bool":
                    AppConfig.set(key, key in request.form)
                    continue
                if ftype in ("int", "slider"):
                    try:
                        AppConfig.set(key, int(raw) if raw else field.get("default", 0))
                    except ValueError:
                        errors.append(f"{field['label']}: debe ser un número entero")
                    continue
                if raw or ftype != "password":   # no sobreescribir password vacío
                    AppConfig.set(key, raw)

        # Campos LLM compartidos
        for key in ("llm_base_url", "llm_api_key", "llm_model", "evaluation_prompt"):
            val = request.form.get(key, "").strip()
            if val:
                AppConfig.set(key, val)

        # Telegram
        for key in ("telegram_token", "telegram_chat_id"):
            val = request.form.get(key, "").strip()
            if val:
                AppConfig.set(key, val)

        # CV generation
        for key in ("cv_tailoring_prompt", "cover_letter_prompt"):
            val = request.form.get(key, "").strip()
            if val:
                AppConfig.set(key, val)
        AppConfig.set("cv_generation_enabled", "cv_generation_enabled" in request.form)
        try:
            AppConfig.set(
                "cv_auto_generate_min_score",
                int(request.form.get("cv_auto_generate_min_score", 9)),
            )
        except ValueError:
            pass
        tpl = request.form.get("cv_default_template", "classic")
        from cv_generator import CV_TEMPLATE_NAMES
        if tpl in CV_TEMPLATE_NAMES:
            AppConfig.set("cv_default_template", tpl)

        return redirect(url_for("config_view", saved=1))

    # ── Logs ───────────────────────────────────────────────────────────────────
    @app.route("/logs")
    def logs():
        return render_template("logs.html", sources=list(REGISTRY.keys()))

    # ── API: trigger ───────────────────────────────────────────────────────────
    @app.route("/api/trigger/<source>", methods=["POST"])
    def api_trigger(source):
        if source not in REGISTRY:
            return jsonify({"ok": False, "message": f"Provider '{source}' no existe"}), 404
        from scheduler import _running
        if _running.get(source):
            return jsonify({"ok": False, "message": "Ya hay un ciclo en curso"}), 409
        trigger_now(source)
        return jsonify({"ok": True, "message": f"Ciclo de {source} iniciado"})

    # ── API: scheduler pause/resume ────────────────────────────────────────────
    @app.route("/api/scheduler/<source>/<action>", methods=["POST"])
    def api_scheduler_action(source, action):
        if source not in REGISTRY:
            return jsonify({"ok": False, "message": "Provider no existe"}), 404
        if action == "pause":
            pause_source(source)
        elif action == "resume":
            resume_source(source)
        else:
            return jsonify({"ok": False, "message": "Acción inválida"}), 400
        return jsonify({"ok": True, "status": "paused" if action == "pause" else "active"})

    # ── API: stats ─────────────────────────────────────────────────────────────
    @app.route("/api/stats")
    def api_stats():
        from scheduler import _running
        recent = ProcessedJob.recent(hours=24)
        result = {}
        for sid in REGISTRY:
            last_run_log = (RunLog.query
                            .filter_by(source=sid)
                            .order_by(RunLog.started_at.desc())
                            .first())
            if _running.get(sid):
                status = "running"
            elif _is_paused(sid):
                status = "paused"
            else:
                status = "idle"

            result[sid] = {
                "last_run": last_run_log.finished_at.isoformat() if last_run_log and last_run_log.finished_at else None,
                "next_run": get_next_run(sid).isoformat() if get_next_run(sid) else None,
                "status":   status,
            }

        result["today"] = {
            "found":    len(recent),
            "notified": sum(1 for j in recent if j.notified),
            "applied":  sum(1 for j in recent if j.applied),
        }
        return jsonify(result)

    # ── Scoring determinista ───────────────────────────────────────────────────
    @app.route("/scoring", methods=["GET"])
    def scoring_view():
        current = AppConfig.get_all()
        return render_template("scoring.html", current=current,
                               saved=request.args.get("saved"))

    @app.route("/scoring", methods=["POST"])
    def scoring_save():
        for key in ("scoring_positive", "scoring_negative"):
            raw = request.form.get(key + "_json", "[]")
            try:
                terms = [[row[0].strip(), int(row[1])]
                         for row in _json.loads(raw)
                         if row[0].strip()]
            except Exception:
                terms = []
            AppConfig.set(key, terms)
        return redirect(url_for("scoring_view", saved=1))

    # ── Perfil de candidato ────────────────────────────────────────────────────
    @app.route("/candidate", methods=["GET"])
    def candidate_view():
        current = AppConfig.get_all()
        return render_template("candidate.html", current=current,
                               saved=request.args.get("saved"))

    @app.route("/candidate", methods=["POST"])
    def candidate_save():
        AppConfig.set("candidate_seeking", request.form.get("candidate_seeking", "").strip())
        AppConfig.set("candidate_about",   request.form.get("candidate_about",   "").strip())
        raw_skills = request.form.get("candidate_skills_json", "[]")
        try:
            skills = [s.strip() for s in _json.loads(raw_skills) if s.strip()]
        except Exception:
            skills = []
        AppConfig.set("candidate_skills", skills)
        AppConfig.set("cv_base_curriculum", request.form.get("candidate_cv_markdown", "").strip())
        return redirect(url_for("candidate_view", saved=1))

    # ── CV viewer ──────────────────────────────────────────────────────────────
    @app.route("/cv/<job_id>")
    def cv_view(job_id):
        job_record = ProcessedJob.query.filter_by(job_id=job_id).first_or_404()
        cv_record  = GeneratedCV.query.filter_by(job_id=job_id).first()
        from cv_generator import CV_TEMPLATE_NAMES
        default_tpl = get_config().get("cv_default_template", "classic")
        return render_template(
            "cv.html",
            job=job_record,
            cv=cv_record,
            cv_templates=CV_TEMPLATE_NAMES,
            default_template=default_tpl,
        )

    @app.route("/api/cv/generate/<job_id>", methods=["POST"])
    def api_cv_generate(job_id):
        from cv_generator import generate_and_store
        job_record = ProcessedJob.query.filter_by(job_id=job_id).first_or_404()

        class _JobProxy:
            pass
        j           = _JobProxy()
        j.job_id    = job_record.job_id
        j.title     = job_record.title
        j.company   = job_record.company
        j.location  = job_record.location
        j.url       = job_record.url
        j.source    = job_record.source
        j.full_desc = job_record.full_desc or ""
        j.preview_text = job_record.llm_reason or ""
        j.final_score  = job_record.llm_score

        doc = request.args.get("doc", "both")  # "cv" | "cover_letter" | "both"
        ok = generate_and_store(
            j, get_config(),
            db_session=db.session,
            emit=make_log_callback("cv_generator"),
            only=doc if doc in ("cv", "cover_letter") else None,
        )
        return jsonify({"ok": ok, "job_id": job_id})

    @app.route("/api/cv/<job_id>/download")
    def api_cv_download(job_id):
        from flask import Response, abort
        cv_record = GeneratedCV.query.filter_by(job_id=job_id).first_or_404()
        doc = request.args.get("doc", "cv")
        fmt = request.args.get("fmt", "md")

        if doc == "cv":
            content       = cv_record.cv_markdown or ""
            filename_base = f"cv_{job_id}"
        elif doc == "cover_letter":
            content       = cv_record.cover_letter_markdown or ""
            filename_base = f"carta_{job_id}"
        else:
            abort(400)

        if not content:
            abort(404)

        if fmt == "pdf":
            from cv_generator import markdown_to_pdf_bytes
            try:
                tpl = request.args.get("template", get_config().get("cv_default_template", "classic"))
                pdf = markdown_to_pdf_bytes(content, template=tpl)
                return Response(
                    pdf,
                    mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{filename_base}.pdf"'},
                )
            except ImportError:
                return jsonify({"error": "WeasyPrint no instalado"}), 501
            except Exception as e:
                return jsonify({"error": str(e)}), 500

        return Response(
            content,
            mimetype="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename_base}.md"'},
        )

    # ── API: Telegram test ─────────────────────────────────────────────────────
    @app.route("/api/telegram/test", methods=["POST"])
    def api_telegram_test():
        from notifications import send_telegram_test
        ok = send_telegram_test(AppConfig.get_all())
        return jsonify({"ok": ok})


def _is_paused(source_id: str) -> bool:
    """Comprueba si el job del scheduler está en pausa."""
    try:
        from scheduler import get_scheduler
        sched = get_scheduler()
        job = sched.get_job(f"provider_{source_id}")
        return job is not None and job.next_run_time is None
    except Exception:
        return False


# ── Arranque ───────────────────────────────────────────────────────────────────

def init_default_config():
    """Pobla AppConfig con defaults de cada provider si está vacío."""
    from providers import REGISTRY

    if AppConfig.query.count() > 0:
        return

    # LLM compartido
    defaults_llm = {
        "llm_base_url":       "http://localhost:11434/v1",
        "llm_api_key":        "ollama",
        "llm_model":          "llama3.1:8b",
        "evaluation_prompt":  (
            "Eres un asistente que evalúa ofertas de empleo en ciberseguridad.\n"
            "Responde ÚNICAMENTE con JSON: {\"score\": <0-10>, \"go\": <true|false>, \"reason\": \"<frase corta>\"}"
        ),
        "telegram_token":     "",
        "telegram_chat_id":   "",
    }
    for k, v in defaults_llm.items():
        AppConfig.set(k, v)

    # Scoring determinista
    from job_common import _POSITIVE, _NEGATIVE
    AppConfig.set("scoring_positive", [[k, v] for k, v in _POSITIVE])
    AppConfig.set("scoring_negative", [[k, v] for k, v in _NEGATIVE])

    # CV generation
    from cv_generator import DEFAULT_CV_TAILORING_PROMPT, DEFAULT_COVER_LETTER_PROMPT
    defaults_cv = {
        "cv_generation_enabled":      False,
        "cv_auto_generate_min_score": 9,
        "cv_base_curriculum":         "",
        "cv_tailoring_prompt":        DEFAULT_CV_TAILORING_PROMPT,
        "cover_letter_prompt":        DEFAULT_COVER_LETTER_PROMPT,
        "cv_default_template":        "classic",
    }
    for k, v in defaults_cv.items():
        AppConfig.set(k, v)

    # Candidato
    defaults_candidate = {
        "candidate_seeking": "",
        "candidate_about":   "",
        "candidate_skills":  [],
    }
    for k, v in defaults_candidate.items():
        AppConfig.set(k, v)

    # Defaults de cada provider
    for sid, cls in REGISTRY.items():
        for field in cls.config_schema():
            AppConfig.set(field["key"], field["default"])


if __name__ == "__main__":
    # Punto de entrada legacy — usar run.py en su lugar para evitar
    # el doble-import de este módulo como __main__ y como 'app'.
    import run  # noqa: F401 — delega al entry point correcto
