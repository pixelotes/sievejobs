# CLAUDE.md — Instrucciones para Claude Code
# Proyecto: tecnobot — GUI web para job scraper + LLM evaluator

## Contexto

Este repositorio ya contiene tres scripts funcionales que debes adaptar, NO reescribir desde cero:

- `job_common.py` — abstracciones compartidas: `Job`, `AppliedJobsLog`, `DeterministicScorer`, `evaluate_llm`
- `tecnoempleo_bot.py` — scraper de Tecnoempleo con pipeline de 3 capas
- `linkedin_bot.py` — monitor RSS de LinkedIn con Telegram y Easy Apply

Tu tarea es construir una aplicación web encima de ellos usando una **arquitectura de plugins**.
Cada fuente de empleo es un `JobProvider` intercambiable. Los scripts existentes contienen
la lógica de negocio probada — tu trabajo es extraerla a providers y exponerla via GUI.

---

## Stack elegido

- **Backend**: Flask + Flask-SocketIO (WebSockets para logs en tiempo real)
- **Scheduler**: APScheduler (BackgroundScheduler, persistencia en SQLite) — **provider-agnostic**
- **Base de datos**: SQLite vía SQLAlchemy (reemplaza el applied_jobs.json)
- **Frontend**: HTML + TailwindCSS CDN + Alpine.js (sin build step, sin npm)
- **HTTP scraping**: `curl_cffi` para Tecnoempleo (TLS fingerprint spoofing), `requests` para Telegram/LinkedIn RSS
- **Browser automation**: Playwright para LinkedIn Easy Apply

Sin React, sin webpack, sin node_modules. Todo server-side rendering con Jinja2
excepto las actualizaciones en tiempo real via SocketIO.

---

## Estructura de ficheros objetivo

```
tecnobot/
├── CLAUDE.md
├── app.py                     ← Flask app factory + SocketIO + rutas principales
├── scheduler.py               ← APScheduler provider-agnostic
├── models.py                  ← SQLAlchemy models (reemplaza applied_jobs.json)
├── notifications.py           ← Telegram centralizado + dedup
├── job_common.py              ← EXISTENTE — Job, DeterministicScorer, evaluate_llm
├── config.py                  ← get_config() desde DB
├── requirements.txt
├── providers/
│   ├── __init__.py            ← auto-discovery + REGISTRY dict
│   ├── base.py                ← JobProvider ABC
│   ├── tecnoempleo.py         ← lógica scraper con curl_cffi
│   └── linkedin.py            ← lógica LinkedIn con playwright
├── tecnoempleo_bot.py         ← thin CLI wrapper → importa de providers/tecnoempleo
├── linkedin_bot.py            ← thin CLI wrapper → importa de providers/linkedin
├── templates/
│   ├── base.html              ← layout con sidebar y navbar
│   ├── dashboard.html         ← cards generadas desde REGISTRY
│   ├── jobs.html              ← tabla de ofertas con filtros
│   ├── config.html            ← formulario auto-generado desde config_schema()
│   └── logs.html              ← stream de logs en tiempo real
└── static/
    └── app.js                 ← Alpine.js components + SocketIO client (< 200 líneas)
```

---

## Paso 1 — Modelos SQLAlchemy (`models.py`)

Crea los siguientes modelos. Sustituyen a `applied_jobs.json`.

### `ProcessedJob`
Equivale a una entrada del JSON actual. Campos:
- `id` (Integer, PK, autoincrement)
- `job_id` (String, unique, indexed) — el rf-XXX o li-XXXXXXXXX
- `title`, `company`, `location`, `url` (String)
- `source` (String) — "tecnoempleo" | "linkedin" | cualquier source_id de provider
- `det_score` (Integer, nullable)
- `llm_score` (Integer, nullable)
- `applied` (Boolean, default False)
- `notified` (Boolean, default False)
- `easy_apply` (Boolean, default False)
- `skip_reason` (String, nullable)
- `llm_reason` (String, nullable)
- `processed_at` (DateTime, default utcnow)

Métodos de clase útiles:
- `ProcessedJob.is_known(job_id)` → bool
- `ProcessedJob.mark(job)` → guarda o actualiza desde un objeto `Job`
- `ProcessedJob.recent(hours=24, source=None)` → lista ordenada por processed_at desc

### `AppConfig`
Par clave-valor para toda la configuración de la app. Campos:
- `key` (String, PK)
- `value` (Text) — siempre JSON-serializado
- `updated_at` (DateTime)

Método de clase:
- `AppConfig.get(key, default=None)` → valor deserializado
- `AppConfig.set(key, value)` → serializa y guarda

Los valores de CONFIG de los providers deben migrarse a esta tabla con valores
por defecto via `init_default_config()` llamada al arrancar si la tabla está vacía.
Los defaults vienen de `provider.config_schema()` de cada provider registrado.

### `RunLog`
Log de ejecuciones del scheduler. Campos:
- `id` (Integer, PK)
- `source` (String) — source_id del provider
- `started_at`, `finished_at` (DateTime)
- `jobs_found`, `jobs_notified`, `jobs_applied` (Integer)
- `error` (Text, nullable)

---

## Paso 2 — Sistema de plugins (`providers/`)

### `providers/base.py` — ABC

```python
from abc import ABC, abstractmethod

class JobProvider(ABC):
    source_id: str        # identificador único: "tecnoempleo" | "linkedin" | ...
    display_name: str     # nombre legible para la UI

    @abstractmethod
    def run_once(
        self,
        config: dict,
        db_session=None,
        log_callback=None,
    ) -> dict:
        """
        Ejecuta un ciclo completo: fetch → score → llm → notify → apply.
        log_callback(msg, level="INFO") redirige logs a SocketIO cuando corre en web.
        Devuelve: {"found": int, "notified": int, "applied": int, "errors": int}
        """

    @classmethod
    @abstractmethod
    def config_schema(cls) -> list[dict]:
        """
        Define los campos de configuración para auto-generar el formulario UI.
        Cada campo:
        {
            "key":         str,    # clave en AppConfig
            "label":       str,
            "type":        "text|password|url|textarea|int|bool|slider",
            "default":     any,
            "section":     str,    # agrupa campos en <fieldset>
            "description": str,    # help text opcional
        }
        """
```

### `providers/__init__.py` — auto-discovery

```python
import importlib, pkgutil
from .base import JobProvider

REGISTRY: dict[str, type[JobProvider]] = {}

def _discover():
    for _, name, _ in pkgutil.iter_modules(__path__):
        if name == 'base':
            continue
        mod = importlib.import_module(f'.{name}', package=__name__)
        for attr in vars(mod).values():
            if (isinstance(attr, type)
                    and issubclass(attr, JobProvider)
                    and attr is not JobProvider
                    and hasattr(attr, 'source_id')):
                REGISTRY[attr.source_id] = attr

_discover()
```

Cualquier fichero en `providers/` que defina una subclase de `JobProvider` con
`source_id` queda registrado automáticamente. Para añadir una fuente nueva basta
con crear `providers/mi_fuente.py`.

### `providers/tecnoempleo.py`

- Lógica extraída de `tecnoempleo_bot.py` (scraping + pipeline 3 capas)
- HTTP con **`curl_cffi`** (`from curl_cffi import requests`) en lugar de `requests`
- Llama a `notify_job_if_new()` de `notifications.py` en lugar de aplicar directamente
- `config_schema()` devuelve los campos: search_url, umbrales, delay, credenciales

### `providers/linkedin.py`

- Lógica extraída de `linkedin_bot.py` (RSS fetch + score + LLM + Easy Apply)
- feedparser para RSS, playwright para Easy Apply (sin cambios de lógica)
- Llama a `notify_job_if_new()` de `notifications.py`
- `config_schema()` devuelve: search_urls, umbrales, intervalo, jitter, easy_apply, credenciales

### CLI wrappers (thin)

Los scripts originales se convierten en thin wrappers CLI que importan del provider:

```python
# tecnoempleo_bot.py
from providers.tecnoempleo import TecnoempleoProvider

CONFIG = { ... }   # valores por defecto (sin cambios de interfaz para el usuario)

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description="Tecnoempleo Job Bot")
    parser.add_argument("--url",       required=True)
    parser.add_argument("--dry-run",   action="store_true")
    parser.add_argument("--no-detail", action="store_true")
    args = parser.parse_args()
    TecnoempleoProvider().run_once(
        config={**CONFIG, "search_url": args.url,
                "dry_run": args.dry_run, "no_detail": args.no_detail},
        log_callback=lambda msg, level="INFO": print(f"[{level}] {msg}"),
    )
```

```python
# linkedin_bot.py
from providers.linkedin import LinkedInProvider

CONFIG = { ... }   # valores por defecto

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description="LinkedIn Job Bot")
    parser.add_argument("--once",     action="store_true")
    parser.add_argument("--dry-run",  action="store_true")
    parser.add_argument("--no-apply", action="store_true")
    args = parser.parse_args()
    LinkedInProvider().run_once(
        config={**CONFIG, "dry_run": args.dry_run, "no_apply": args.no_apply},
        log_callback=lambda msg, level="INFO": print(f"[{level}] {msg}"),
    )
```

---

## Paso 3 — Notificaciones centralizadas (`notifications.py`)

Importado por todos los providers. Centraliza Telegram + deduplicación.

```python
def notify_job_if_new(
    job: Job,
    config: dict,
    db_session=None,    # None → dedup vía AppliedJobsLog JSON (modo CLI)
) -> bool:
    """
    Envía notificación Telegram SOLO si el job no ha sido notificado antes.
    - Modo web (db_session): comprueba ProcessedJob.notified en SQLite
    - Modo CLI (db_session=None): comprueba AppliedJobsLog JSON
    Devuelve True si se envió la notificación.
    """

def send_telegram(job: Job, config: dict) -> bool:
    """Envía el mensaje Telegram. No comprueba dedup."""

def send_telegram_test(config: dict) -> bool:
    """Mensaje de prueba para el botón en la UI de config."""
```

**Garantía de no-duplicados:**
- En modo web: `ProcessedJob.notified=True` persiste en SQLite → no se repite entre runs,
  entre providers ni si el mismo job aparece en múltiples fuentes
- En modo CLI: fallback al JSON `applied_jobs.json` (comportamiento actual sin cambios)

---

## Paso 4 — Scheduler provider-agnostic (`scheduler.py`)

```python
from providers import REGISTRY

def create_scheduler(app): ...

# Funciones genéricas (source_id puede ser cualquier key de REGISTRY)
def schedule_provider(source_id: str, interval_minutes: int, **kwargs)
def pause_source(source_id: str)
def resume_source(source_id: str)
def trigger_now(source_id: str)
def get_next_run(source_id: str) -> datetime | None
def restore_scheduled_jobs(scheduler)   # restaura desde AppConfig al arrancar
```

Job wrapper genérico:
```python
def _make_job_wrapper(source_id: str):
    def wrapper():
        with app.app_context():
            _running[source_id] = True
            try:
                provider = REGISTRY[source_id]()
                stats = provider.run_once(
                    config=get_config(source_id),
                    db_session=db.session,
                    log_callback=make_log_callback(source_id),
                )
                # Escribir RunLog
            except Exception as e:
                # Registrar en RunLog.error, emitir log_line nivel ERROR
            finally:
                _running[source_id] = False
    return wrapper

_running: dict[str, bool] = {sid: False for sid in REGISTRY}
```

---

## Paso 5 — Flask app (`app.py`)

### Setup

```python
app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///tecnobot.db'
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')
```

### Rutas

#### `GET /` → `dashboard.html`
- Stats últimas 24h por fuente
- Estado de cada provider en REGISTRY: activo/pausado/running, próxima ejecución
- Últimas 5 ejecuciones (RunLog)
- Count total de ProcessedJob por fuente

#### `GET /jobs` → `jobs.html`
Query params: `source`, `status`, `q`, `page` (20 items/página)

#### `GET /config` → `config.html`
Secciones generadas desde `provider.config_schema()` para cada provider en REGISTRY,
más sección LLM compartida.

#### `POST /config` → redirect `/config`
Valida y guarda en AppConfig.

#### `POST /api/trigger/<source>`
Válido para cualquier `source` en `REGISTRY`. Responde `{"ok": true}`.

#### `POST /api/scheduler/<source>/<action>`
`action` ∈ `{pause, resume}`.

#### `GET /api/stats`
```json
{
  "<source_id>": {"last_run": "...", "next_run": "...", "status": "running|idle|paused"},
  "today": {"found": 0, "notified": 0, "applied": 0}
}
```
Itera sobre `REGISTRY.keys()` (no hardcoded).

#### `GET /logs` → `logs.html`

### SocketIO events (emitidos por el servidor)
- `log_line` — `{"source": "...", "level": "INFO", "msg": "...", "ts": "..."}`
- `job_found` — `{"job_id": "...", "title": "...", "score": 8, "source": "..."}`
- `cycle_done` — `{"source": "...", "stats": {...}}`

---

## Paso 6 — Templates

### `base.html`
- Sidebar: Dashboard, Ofertas, Configuración, Logs
- Navbar: badge de estado por cada provider en REGISTRY (verde/amarillo/rojo)
- TailwindCSS CDN, Alpine.js CDN, SocketIO client CDN
- Dark mode toggle

### `dashboard.html`
- 4 stat cards: Ofertas hoy, Notificadas, Aplicadas, En historial
- Una scheduler card por provider en REGISTRY (generadas dinámicamente)
  - Badge de estado, próxima ejecución, botones Ejecutar/Pausar/Reanudar, última ejecución
- Tabla últimas 10 ofertas procesadas
- Stat cards actualizadas cada 30s vía fetch a `/api/stats`

### `jobs.html`
- Filtros: fuente (opciones generadas desde REGISTRY), estado, búsqueda
- Tabla: Fuente, Título (link), Empresa, Ubicación, Det., LLM, Estado, Fecha
- Badges de color por score (verde ≥7, amarillo ≥4, rojo <4)
- Paginación

### `config.html`
- Sección **LLM compartida**: base_url, api_key, model, evaluation_prompt
- Una `<fieldset>` por provider, auto-generada desde `provider.config_schema()`
- Sección **Telegram**: token, chat_id, botón "Enviar mensaje de prueba"
- Botón guardar sticky + toast de feedback

### `logs.html`
- Terminal oscura con stream SocketIO en tiempo real
- Filtro por fuente client-side (Alpine.js), opciones generadas desde REGISTRY
- Auto-scroll toggle, botón limpiar pantalla

---

## Paso 7 — `static/app.js` (< 200 líneas)

1. SocketIO listener global
2. Alpine component `schedulerStatus` — polling de `/api/stats`
3. Alpine component `logTerminal` — renderiza líneas con scroll automático
4. Helper `triggerRun(source)` — POST a `/api/trigger/<source>` con spinner

---

## Paso 8 — `config.py`

```python
def get_config(source: str = None) -> dict:
    """
    source=None → toda la config
    source="linkedin" → solo claves con prefijo "linkedin_" + claves LLM compartidas
    """
```

---

## Paso 9 — Arranque (`app.py` final)

```python
if __name__ == '__main__':
    with app.app_context():
        db.create_all()
        init_default_config()   # pobla AppConfig desde config_schema() de cada provider
    scheduler = create_scheduler(app)
    restore_scheduled_jobs(scheduler)
    socketio.run(app, debug=False, host='0.0.0.0', port=5000)
```

`init_default_config()` itera `REGISTRY` y toma los defaults de `config_schema()`.

---

## Consideraciones importantes

### Threading y Flask app context
Los jobs de APScheduler corren en threads separados:
```python
def job_wrapper():
    with app.app_context():
        provider.run_once(config=get_config(), db_session=db.session, log_callback=emit_log)
```

### log_callback y SocketIO
```python
def make_log_callback(source: str):
    def callback(msg: str, level: str = "INFO"):
        socketio.emit('log_line', {
            'source': source, 'level': level,
            'msg': msg, 'ts': datetime.utcnow().isoformat()
        })
    return callback
```

### Seguridad mínima
- `linkedin_password` cifrado con `cryptography.fernet` o via env var `LINKEDIN_PASSWORD`
- No exponer 0.0.0.0 en producción sin autenticación

### Easy Apply desactivado por defecto
`easy_apply_enabled` = False en defaults. Aviso visible en UI cuando se activa.

### Estado "running"
```python
_running: dict[str, bool] = {sid: False for sid in REGISTRY}
```
Evita ejecuciones paralelas del mismo provider.

---

## Orden de implementación sugerido

1. `models.py` + `app.py` básico + `db.create_all()`
2. `providers/base.py` + `providers/__init__.py` (auto-discovery)
3. `notifications.py` (Telegram centralizado + dedup)
4. `providers/tecnoempleo.py` (lógica de tecnoempleo_bot con curl_cffi)
5. `providers/linkedin.py` (lógica de linkedin_bot con playwright)
6. CLI wrappers thin en `tecnoempleo_bot.py` y `linkedin_bot.py`
7. `scheduler.py` provider-agnostic + `config.py`
8. Rutas Flask + templates + `static/app.js`

---

## Dependencias (`requirements.txt`)

```
flask>=3.0.0
flask-socketio>=5.3.6
flask-sqlalchemy>=3.1.1
apscheduler>=3.10.4
sqlalchemy>=2.0.0
eventlet>=0.35.1
cryptography>=42.0.0
curl_cffi>=0.7.0          # Tecnoempleo: TLS fingerprint spoofing
requests>=2.31.0          # Telegram, LinkedIn RSS
beautifulsoup4>=4.12.0
feedparser>=6.0.10
openai>=1.12.0
playwright>=1.42.0
rich>=13.7.0
python-dotenv>=1.0.0
```

---

## Entorno de desarrollo

Usar siempre un virtualenv dedicado. **Nunca instalar en el sistema.**

```bash
python -m venv .venv
source .venv/bin/activate       # Linux/macOS
# .venv\Scripts\activate        # Windows

pip install -r requirements.txt
playwright install chromium
```

Añadir `.venv/` al `.gitignore`.

---

## Prueba de humo final

```bash
source .venv/bin/activate

# CLI sigue funcionando sin Flask
python tecnoempleo_bot.py --url "https://www.tecnoempleo.com/..." --dry-run
python linkedin_bot.py --once --dry-run

# Web
python app.py
# → http://localhost:5000
# → Dashboard muestra una card por provider en REGISTRY (tecnoempleo, linkedin)
# → Config muestra secciones auto-generadas desde config_schema()
# → "Ejecutar ahora" dispara run_once() del provider y los logs aparecen en /logs
# → No se envían Telegram duplicados si el mismo job aparece dos veces
```
