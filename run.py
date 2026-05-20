"""
run.py — Punto de entrada para tecnobot.

Usar SIEMPRE este fichero en lugar de `python app.py` para evitar el bug de
doble-import: cuando app.py se ejecuta como __main__, el módulo queda
registrado bajo __main__, y cuando scheduler.py hace `from app import socketio`
Python reimporta app.py como módulo 'app' fresco con socketio.server=None.

Correcto:   python run.py
Incorrecto: python app.py
"""

import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

from app import create_app, socketio, init_default_config
from models import db

app = create_app()

with app.app_context():
    db.create_all()
    init_default_config()
    # ── Schema migrations (safe, idempotent) ─────────────────────────────────
    from sqlalchemy import text, inspect as sa_inspect
    with db.engine.connect() as conn:
        existing = {c["name"] for c in sa_inspect(db.engine).get_columns("processed_jobs")}
        if "full_desc" not in existing:
            conn.execute(text("ALTER TABLE processed_jobs ADD COLUMN full_desc TEXT"))
            conn.commit()
            logging.getLogger(__name__).info("Migración: añadida columna processed_jobs.full_desc")

from scheduler import create_scheduler, restore_scheduled_jobs

scheduler = create_scheduler(app)
restore_scheduled_jobs(scheduler)

if __name__ == "__main__":
    socketio.run(app, debug=False, host="0.0.0.0", port=5000)
