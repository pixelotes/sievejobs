# sievejobs

<img src="static/applogo2.png" width="200"/>

Agregador de ofertas de empleo con pipeline de evaluación por LLM, scoring determinista configurable, alertas Telegram y generación automática de CV adaptado y carta de presentación.

---

## Qué hace

1. **Scraping periódico** de múltiples portales de empleo
2. **Scoring determinista** — cada oferta se puntúa sumando keywords configurables (positivos y negativos con pesos)
3. **Evaluación LLM** — las ofertas que superan el umbral se contrastan contra tu CV usando una LLM
4. **Alerta Telegram** con deduplicación garantizada (no repite avisos)
5. **Generación de documentos** — CV adaptado a la oferta + carta de presentación, descargables en Markdown

Todo gestionado desde un dashboard web con logs en tiempo real.

---

## Fuentes de empleo

| Portal | Método |
|--------|--------|
| Tecnoempleo | Scraping HTML (`curl_cffi`) |
| InfoJobs | Scraping HTML |
| Michael Page | Scraping HTML |
| RemoteOK | API JSON pública |
| WeWorkRemotely | RSS |
| RealWorkFromAnywhere | Scraping HTML |

> LinkedIn está implementado como provider pero desactivado por defecto.

---

## Inicio rápido

```bash
# 1. Clonar y preparar entorno
git clone <repo>
cd sievejobs
python3 -m venv .venv
source .venv/bin/activate

# 2. Instalar dependencias
pip install -r requirements.txt

# 3. Arrancar
python run.py
# → http://localhost:5000
```

Configura LLM, Telegram, scoring y tu perfil desde la propia web antes de lanzar el primer ciclo.

---

## Stack

| Capa | Tecnología |
|------|-----------|
| Backend | Flask + Flask-SocketIO |
| Base de datos | SQLite vía SQLAlchemy |
| Scheduler | APScheduler (BackgroundScheduler) |
| Frontend | Bootstrap 5 + Alpine.js (sin build step) |
| Scraping HTTP | `curl_cffi` (Tecnoempleo), `requests` + `feedparser` |
| LLM | OpenAI-compatible (Ollama, LM Studio, OpenAI…) |

---

## Pipeline de evaluación

```
Scraping
   │
   ▼
Scorer determinista  ──────────────── keywords + pesos configurables desde /scoring
   │ (supera umbral det_score)
   ▼
Evaluación LLM  ─────────────────── contrasta la oferta con tu CV (perfil en /candidate)
   │ (supera umbral llm_score)
   ▼
Alerta Telegram  ──────────────────  dedup por ProcessedJob.notified en SQLite
   │
   ▼
Generación CV + carta  ─────────────  opcional, bajo demanda desde /jobs
```

---

## Configuración

Toda la configuración se gestiona desde la web, sin tocar ficheros:

| Sección | URL | Qué configura |
|---------|-----|---------------|
| LLM | `/config` | base_url, api_key, model, prompt de evaluación |
| Telegram | `/config` | token y chat_id; botón de prueba |
| Scoring | `/scoring` | keywords positivos/negativos con pesos numéricos |
| Perfil | `/candidate` | CV base, qué buscas — usado por la LLM y el generador de documentos |
| Providers | `/config` | URLs de búsqueda, umbrales, intervalos por fuente |

---

## LLM compatible

Por defecto apunta a Ollama local. Para cambiar:

| Proveedor | base_url | api_key | model |
|-----------|----------|---------|-------|
| Ollama local | `http://localhost:11434/v1` | `ollama` | `llama3.1:8b` |
| OpenAI | `https://api.openai.com/v1` | `sk-...` | `gpt-4o-mini` |
| LM Studio | `http://localhost:1234/v1` | `lm-studio` | (el que tengas) |

---

## Notificaciones Telegram

Para configurar el bot:
1. Crear un bot con [@BotFather](https://t.me/BotFather) y obtener el token
2. **Enviar `/start` al bot** desde tu cuenta (obligatorio para que pueda escribirte)
3. Obtener **tu chat_id de usuario** (NO el del bot) con [@userinfobot](https://t.me/userinfobot)
4. Introducir token y chat_id en **Configuración → Telegram** y usar el botón de prueba

---

## Sistema de plugins

Cada fuente de empleo es un `JobProvider`. Para añadir una nueva basta con crear un fichero en `providers/`:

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

## Variables de entorno (opcional)

```bash
DATABASE_URL=sqlite:///sievejobs.db  # ruta de la DB (por defecto)
SECRET_KEY=cambia_esto_en_produccion
```
