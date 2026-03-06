# tecnobot

GUI web para buscar ofertas de empleo en ciberseguridad, evaluarlas con una LLM local y recibir notificaciones en Telegram.

## Qué hace

- Scraping periódico de **Tecnoempleo** y **LinkedIn** (RSS)
- Pipeline de evaluación en 3 capas: scorer determinista → LLM preview → LLM detalle
- Notificaciones **Telegram** con deduplicación garantizada (no repite avisos)
- **Easy Apply** automático en LinkedIn (desactivado por defecto)
- **Dashboard web** con logs en tiempo real, historial de ofertas y gestión del scheduler
- **Sistema de plugins**: añadir una nueva fuente es crear un fichero en `providers/`

---

## Inicio rápido

```bash
# 1. Clonar y preparar entorno
git clone <repo>
cd tecnobot
python3 -m venv .venv
source .venv/bin/activate

# 2. Instalar dependencias
pip install -r requirements.txt
playwright install chromium

# 3. Arrancar
python run.py
# → http://localhost:5000
```

Configura LLM, Telegram y URLs de búsqueda desde **⚙️ Configuración** en la web.

---

## Stack

| Capa | Tecnología |
|------|-----------|
| Backend | Flask + Flask-SocketIO |
| Base de datos | SQLite vía SQLAlchemy |
| Scheduler | APScheduler (BackgroundScheduler) |
| Frontend | TailwindCSS CDN + Alpine.js (sin build step) |
| Scraping HTTP | `curl_cffi` (Tecnoempleo), `feedparser` (LinkedIn RSS) |
| Browser | Playwright (Tecnoempleo apply, LinkedIn Easy Apply) |
| LLM | OpenAI-compatible (Ollama, LM Studio, OpenAI…) |

---

## Estructura

```
tecnobot/
├── app.py                  # Flask app factory + rutas + SocketIO
├── scheduler.py            # APScheduler provider-agnostic
├── models.py               # SQLAlchemy: ProcessedJob, AppConfig, RunLog
├── notifications.py        # Telegram centralizado con dedup
├── config.py               # get_config() desde AppConfig en DB
├── job_common.py           # Job, DeterministicScorer, evaluate_llm, AppliedJobsLog
│
├── providers/
│   ├── base.py             # JobProvider ABC
│   ├── __init__.py         # Auto-discovery → REGISTRY
│   ├── tecnoempleo.py      # Scraper Tecnoempleo (curl_cffi)
│   └── linkedin.py         # RSS LinkedIn + Easy Apply (playwright)
│
├── tecnoempleo_bot.py      # CLI wrapper → python tecnoempleo_bot.py --url "..."
├── linkedin_bot.py         # CLI wrapper → python linkedin_bot.py --once
│
├── templates/              # Jinja2: base, dashboard, jobs, config, logs
└── static/
    └── app.js              # Alpine components + SocketIO client
```

---

## Uso desde CLI

Los scripts originales siguen funcionando sin Flask:

```bash
source .venv/bin/activate

# Tecnoempleo (dry-run: evalúa pero no aplica)
python tecnoempleo_bot.py --url "https://www.tecnoempleo.com/ofertas-trabajo/..." --dry-run

# LinkedIn (un ciclo)
python linkedin_bot.py --once --dry-run
python linkedin_bot.py --once --no-apply   # notifica pero no Easy Apply
```

---

## Sistema de plugins

Cada fuente de empleo es un `JobProvider`. Para añadir una nueva:

```python
# providers/mi_fuente.py
from providers.base import JobProvider

class MiFuenteProvider(JobProvider):
    source_id    = "mi_fuente"
    display_name = "Mi Fuente"

    def run_once(self, config, db_session=None, log_callback=None) -> dict:
        # fetch → score → llm → notify_job_if_new(job, config, db_session)
        return {"found": 0, "notified": 0, "applied": 0, "errors": 0}

    @classmethod
    def config_schema(cls) -> list[dict]:
        return [
            {"key": "mi_fuente_url", "label": "URL", "type": "url",
             "default": "", "section": "Mi Fuente"},
        ]
```

Al arrancar, el provider aparece automáticamente en el dashboard y en la configuración.

---

## Notificaciones Telegram

Las notificaciones pasan siempre por `notifications.notify_job_if_new()`, que garantiza:

- **No duplicados**: si una oferta ya fue notificada (flag `ProcessedJob.notified`), se omite aunque el provider vuelva a encontrarla
- **Funciona en CLI**: cuando no hay sesión de DB, el dedup usa `applied_jobs.json`

Para configurar el bot de Telegram:
1. Crear un bot con [@BotFather](https://t.me/BotFather) y obtener el token
2. Obtener el `chat_id` vía `https://api.telegram.org/bot<TOKEN>/getUpdates`
3. Introducir ambos en **⚙️ Configuración → Telegram** y usar el botón de prueba

---

## LLM compatible

Por defecto apunta a Ollama local (`llama3.1:8b`). Para cambiar:

| Proveedor | base_url | api_key | model |
|-----------|----------|---------|-------|
| Ollama local | `http://localhost:11434/v1` | `ollama` | `llama3.1:8b` |
| OpenAI | `https://api.openai.com/v1` | `sk-...` | `gpt-4o-mini` |
| LM Studio | `http://localhost:1234/v1` | `lm-studio` | (el que tengas) |

---

## Easy Apply

> ⚠️ **Easy Apply puede resultar en bans de cuenta LinkedIn. Úsalo bajo tu responsabilidad.**

Desactivado por defecto. Para activarlo: **⚙️ Configuración → LinkedIn → Habilitar Easy Apply**.

---

## Variables de entorno (opcional)

```bash
DATABASE_URL=sqlite:///tecnobot.db   # ruta de la DB (por defecto)
SECRET_KEY=cambia_esto_en_produccion
```
