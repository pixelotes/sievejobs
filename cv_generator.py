"""
cv_generator.py — Genera CV adaptado y carta de presentación usando la LLM configurada.

Llamado desde:
- providers/*  (auto-generación tras notificación)
- app.py routes (generación manual desde /jobs)

No importa Flask ni db directamente — recibe db_session como parámetro.
"""

import logging
from datetime import datetime, timezone

import httpx
from openai import OpenAI

log = logging.getLogger(__name__)


# ── Prompts por defecto ────────────────────────────────────────────────────────

DEFAULT_CV_TAILORING_PROMPT = """\
Eres un experto en selección de personal y redacción de CVs.
Adapta el CV base proporcionado para la oferta de empleo indicada.
Destaca las habilidades y experiencias más relevantes para el puesto.
Reorganiza secciones si ayuda a destacar el encaje.
NO inventes información que no esté en el CV base.
Responde ÚNICAMENTE con el CV adaptado en formato Markdown, sin texto introductorio ni explicaciones.
"""

DEFAULT_COVER_LETTER_PROMPT = """\
Eres un experto en selección de personal y comunicación profesional.
Redacta una carta de presentación profesional y personalizada para la oferta indicada,
usando el perfil del candidato como base.
La carta debe: presentar al candidato, destacar el encaje con el puesto,
y mostrar motivación genuina. Longitud: 3-4 párrafos concisos.
Sin asunto, fecha, encabezado de email ni despedida con firma literal.
Responde ÚNICAMENTE con la carta en formato Markdown.
"""


# ── API pública ────────────────────────────────────────────────────────────────

def generate_and_store(job, config: dict, db_session=None, emit=None, only: str = None) -> bool:
    """
    only=None          → genera CV + carta
    only="cv"          → solo CV adaptado
    only="cover_letter"→ solo carta de presentación
    """
    """
    Genera CV adaptado + carta de presentación para el job dado.
    Persiste el resultado en GeneratedCV. Devuelve True si no hubo errores.

    job       : instancia de Job (job_common.Job) o proxy compatible.
    config    : dict de configuración (AppConfig.get_all() o subconjunto).
    db_session: SQLAlchemy session. None → no persiste en DB.
    emit      : callable(msg, level="INFO") para logs en tiempo real.
    """
    def _emit(msg: str, level: str = "INFO"):
        log.info(msg) if level == "INFO" else log.warning(msg)
        if emit:
            emit(msg, level)

    base_cv = config.get("cv_base_curriculum", "").strip()
    if not base_cv:
        _emit("cv_base_curriculum vacío — omitiendo generación de CV", "WARNING")
        return False

    llm = OpenAI(
        base_url=config.get("llm_base_url", "http://localhost:11434/v1"),
        api_key =config.get("llm_api_key",  "ollama"),
        # connect rápido; read largo para modelos locales lentos (CPU)
        timeout=httpx.Timeout(connect=15.0, read=900.0, write=30.0, pool=15.0),
    )
    model = config.get("llm_model", "llama3.1:8b")

    # Recuperar valores existentes para no sobreescribir si solo se genera uno
    cv_result = cl_result = None
    if db_session is not None:
        from models import GeneratedCV
        existing = GeneratedCV.query.filter_by(job_id=job.job_id).first()
        if existing:
            cv_result = existing.cv_markdown
            cl_result = existing.cover_letter_markdown

    errors: list[str] = []

    if only != "cover_letter":
        _emit(f"Generando CV para: {job.title[:50]}")
        try:
            cv_result = _generate_tailored_cv(
                job, base_cv, llm, model,
                config.get("cv_tailoring_prompt", DEFAULT_CV_TAILORING_PROMPT),
            )
            _emit("CV adaptado generado.")
        except Exception as e:
            errors.append(f"CV: {e}")
            _emit(f"Error generando CV: {e}", "WARNING")

    if only != "cv":
        _emit(f"Generando carta para: {job.title[:50]}")
        try:
            cl_result = _generate_cover_letter(
                job, base_cv, llm, model,
                config.get("cover_letter_prompt", DEFAULT_COVER_LETTER_PROMPT),
            )
            _emit("Carta de presentación generada.")
        except Exception as e:
            errors.append(f"Carta: {e}")
            _emit(f"Error generando carta: {e}", "WARNING")

    error_msg = "; ".join(errors) if errors else None
    if not errors:
        _emit(f"Generación completada: {job.title[:40]}")

    if db_session is not None:
        _persist_cv(job.job_id, cv_result, cl_result, error_msg, db_session)

    return error_msg is None


# ── Templates visuales para PDF ────────────────────────────────────────────────

CV_TEMPLATE_NAMES: dict[str, str] = {
    "classic":  "Clásico",
    "modern":   "Moderno",
    "minimal":  "Minimalista",
    "ats":      "ATS (sin estilos)",
}

_CV_TEMPLATES: dict[str, str] = {
    "classic": """
        @page { size: A4; margin: 1.8cm; }
        body { font-family: 'Helvetica Neue', Arial, sans-serif;
               font-size: 10.5pt; line-height: 1.55; color: #1a202c; }
        h1   { font-size: 20pt; text-align: center;
               border-bottom: 2px solid #2d3748; padding-bottom: .3em; margin-bottom: .5em; }
        h2   { font-size: 13pt; border-bottom: 1px solid #cbd5e0;
               padding-bottom: .2em; margin-top: 1.2em; color: #2d3748; }
        h3   { font-size: 11pt; color: #4a5568; margin-top: .8em; }
        p    { margin: .4em 0; }
        ul, ol { padding-left: 1.5em; margin: .3em 0; }
        li   { margin-bottom: .15em; }
        a    { color: #2b6cb0; text-decoration: none; }
        hr   { border: none; border-top: 1px solid #e2e8f0; margin: 1em 0; }
        table { width: 100%; border-collapse: collapse; margin: .5em 0; }
        th, td { border: 1px solid #e2e8f0; padding: .3em .6em; font-size: 9.5pt; }
        th   { background: #f7fafc; font-weight: 600; }
        code { background: #f7fafc; padding: .1em .3em; border-radius: 3px; font-size: .88em; }
    """,

    "modern": """
        @page { size: A4; margin: 0; }
        body { font-family: 'Segoe UI', Tahoma, Geneva, sans-serif;
               font-size: 10.5pt; line-height: 1.55; color: #1a202c;
               margin: 0; padding: 0; }
        .page-inner { padding: 1.8cm; padding-top: 0; }
        h1   { font-size: 22pt; text-align: center; color: #ffffff;
               background: #1e3a5f; margin: 0; padding: 1cm 1.8cm .8cm;
               letter-spacing: .03em; }
        h2   { font-size: 12pt; font-weight: 700; color: #1e3a5f;
               margin-top: 1.3em; margin-bottom: .2em; text-transform: uppercase;
               letter-spacing: .06em; }
        h3   { font-size: 10.5pt; color: #374151; margin-top: .7em; }
        p    { margin: .35em 0; }
        ul, ol { padding-left: 1.4em; margin: .3em 0; }
        li   { margin-bottom: .12em; }
        a    { color: #1e40af; text-decoration: none; }
        hr   { border: none; border-top: 2px solid #93c5fd; margin: .9em 0; }
        table { width: 100%; border-collapse: collapse; margin: .5em 0; }
        th, td { border: 1px solid #bfdbfe; padding: .3em .6em; font-size: 9.5pt; }
        th   { background: #eff6ff; font-weight: 600; color: #1e3a5f; }
        code { background: #eff6ff; padding: .1em .3em; border-radius: 3px;
               font-size: .88em; color: #1e3a5f; }
    """,

    "minimal": """
        @page { size: A4; margin: 2cm 2.2cm; }
        body { font-family: Georgia, 'Times New Roman', serif;
               font-size: 10.5pt; line-height: 1.65; color: #111827; }
        h1   { font-size: 22pt; text-align: left; font-weight: 700;
               margin-bottom: .2em; border: none; }
        h2   { font-size: 12pt; font-weight: 600; margin-top: 1.8em;
               margin-bottom: .3em; border: none; }
        h3   { font-size: 10.5pt; font-weight: 600; margin-top: .9em;
               font-style: italic; }
        p    { margin: .4em 0; }
        ul, ol { padding-left: 1.6em; margin: .3em 0; }
        li   { margin-bottom: .18em; }
        a    { color: #111827; text-decoration: underline; }
        hr   { border: none; border-top: 1px solid #d1d5db; margin: 1.2em 0; }
        table { width: 100%; border-collapse: collapse; margin: .5em 0; }
        th, td { border: 1px solid #e5e7eb; padding: .3em .6em; font-size: 9.5pt; }
        th   { font-weight: 600; }
        code { font-family: 'Courier New', monospace; font-size: .9em; }
    """,

    "ats": """
        @page { size: A4; margin: 2.5cm; }
        body { font-family: Arial, sans-serif;
               font-size: 10.5pt; line-height: 1.4; color: #000000; }
        h1   { font-size: 14pt; font-weight: bold; text-align: left;
               border: none; margin-bottom: .3em; }
        h2   { font-size: 11pt; font-weight: bold; margin-top: 1.2em;
               margin-bottom: .2em; border: none; text-transform: uppercase; }
        h3   { font-size: 10.5pt; font-weight: bold; margin-top: .6em; }
        p    { margin: .3em 0; }
        ul, ol { padding-left: 1.5em; margin: .2em 0; }
        li   { margin-bottom: .1em; }
        a    { color: #000000; text-decoration: none; }
        hr   { border: none; border-top: 1px solid #000000; margin: .8em 0; }
        table { width: 100%; border-collapse: collapse; margin: .4em 0; }
        th, td { border: 1px solid #000000; padding: .25em .5em; font-size: 10pt; }
        th   { font-weight: bold; }
        code { font-family: 'Courier New', monospace; font-size: .9em; }
    """,
}


def markdown_to_pdf_bytes(markdown_text: str, template: str = "classic") -> bytes:
    """
    Convierte Markdown a PDF con el tema visual indicado.
    Requiere: weasyprint, markdown2.
    """
    import markdown2
    import weasyprint

    html_body = markdown2.markdown(
        markdown_text,
        extras=["tables", "fenced-code-blocks", "strike", "target-blank-links"],
    )
    css = _CV_TEMPLATES.get(template, _CV_TEMPLATES["classic"])

    # El template 'modern' usa un div wrapper para el padding interior
    if template == "modern":
        html_body = f'<div class="page-inner">{html_body}</div>'

    full_html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<style>{css}</style></head><body>{html_body}</body></html>"
    )
    return weasyprint.HTML(string=full_html).write_pdf()


# ── Internos ───────────────────────────────────────────────────────────────────

def _build_job_context(job) -> str:
    desc = (getattr(job, "full_desc", "") or "") or (getattr(job, "preview_text", "") or "")
    return (
        f"**Oferta de empleo:**\n"
        f"- Título: {job.title}\n"
        f"- Empresa: {job.company}\n"
        f"- Ubicación: {job.location}\n"
        f"- Fuente: {job.source}\n"
        f"- URL: {job.url}\n\n"
        f"**Descripción del puesto:**\n{desc[:6000]}"
    )


def _generate_tailored_cv(job, base_cv: str, llm: OpenAI, model: str, system_prompt: str) -> str:
    user_msg = f"CV BASE DEL CANDIDATO:\n\n{base_cv}\n\n---\n\n{_build_job_context(job)}"
    resp = llm.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_msg},
        ],
        temperature=0.3,
    )
    result = resp.choices[0].message.content.strip()
    # Descartar posible preámbulo antes del primer encabezado Markdown
    if "# " in result:
        result = result[result.index("# "):]
    return result


def _generate_cover_letter(job, base_cv: str, llm: OpenAI, model: str, system_prompt: str) -> str:
    user_msg = (
        f"PERFIL DEL CANDIDATO (extracto de CV):\n\n{base_cv[:3000]}\n\n"
        f"---\n\n{_build_job_context(job)}"
    )
    resp = llm.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_msg},
        ],
        temperature=0.4,
    )
    return resp.choices[0].message.content.strip()


def _persist_cv(job_id: str, cv_md, cl_md, error, db_session) -> None:
    from models import GeneratedCV, db
    record = GeneratedCV.query.filter_by(job_id=job_id).first()
    if record is None:
        record = GeneratedCV(job_id=job_id)
        db.session.add(record)
    record.cv_markdown           = cv_md
    record.cover_letter_markdown = cl_md
    record.error                 = error
    record.generated_at          = datetime.now(timezone.utc)
    db.session.commit()
