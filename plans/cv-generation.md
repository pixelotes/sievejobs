# Plan: Generación de CV adaptado y carta de presentación

## Contexto

Para cada oferta que supera la evaluación LLM (match), el sistema puede usar el mismo
LLM configurado para generar dos documentos Markdown personalizados:
- **CV adaptado**: variante del CV base que destaca las habilidades más relevantes para esa oferta
- **Carta de presentación**: carta profesional basada en el perfil y la descripción del puesto

Todo es opcional: desactivado por defecto, controlado por `cv_generation_enabled`.

---

## Ficheros a crear / modificar

| Fichero | Cambio |
|---------|--------|
| `models.py` | + modelo `GeneratedCV` |
| `cv_generator.py` | NUEVO — lógica LLM de generación |
| `app.py` | + rutas `/cv/<job_id>`, `GET /api/cv/<job_id>` + config defaults |
| `config.py` _(sin cambios)_ | — |
| `providers/tecnoempleo.py` | + llamada opcional a `generate_and_store` |
| `providers/linkedin.py` | ídem |
| `providers/infojobs.py` | ídem |
| `templates/cv.html` | NUEVO — visualizador de CV + carta |
| `templates/jobs.html` | + botón "📄 CV" por fila si hay CV generado |
| `templates/config.html` | + sección "CV / Carta" |
| `static/app.js` | sin cambios |

---

## 1. Modelo `GeneratedCV` en `models.py`

```python
class GeneratedCV(db.Model):
    __tablename__ = "generated_cvs"

    id                    = db.Column(db.Integer, primary_key=True)
    job_id                = db.Column(db.String(64),
                              db.ForeignKey("processed_jobs.job_id"),
                              unique=True, nullable=False, index=True)
    cv_markdown           = db.Column(db.Text, nullable=True)
    cover_letter_markdown = db.Column(db.Text, nullable=True)
    generated_at          = db.Column(db.DateTime,
                              default=lambda: datetime.now(timezone.utc))
    error                 = db.Column(db.Text, nullable=True)

    job = db.relationship("ProcessedJob", backref=db.backref("cv", uselist=False))
```

---

## 2. `cv_generator.py` (nuevo, ~80 líneas)

```python
def generate_and_store(job, config, db_session=None, emit=None) -> bool:
    """
    Genera CV adaptado + carta de presentación para un job que ha pasado el filtro.
    Guarda en GeneratedCV. Devuelve True si se generó con éxito.
    """

def _generate_tailored_cv(job, base_cv: str, llm, model: str, prompt: str) -> str:
    """Llama al LLM y devuelve el CV adaptado en Markdown."""

def _generate_cover_letter(job, base_cv: str, llm, model: str, prompt: str) -> str:
    """Llama al LLM y devuelve la carta de presentación en Markdown."""
```

### Lógica de `generate_and_store`

1. Comprobar `cv_base_curriculum` no vacío → si vacío, emitir WARNING y retornar False
2. Crear `OpenAI(base_url=..., api_key=..., timeout=120.0)` con la config compartida
3. Llamar `_generate_tailored_cv()` → guarda en `GeneratedCV.cv_markdown`
4. Llamar `_generate_cover_letter()` → guarda en `GeneratedCV.cover_letter_markdown`
5. `db.session.commit()`
6. Emitir log: `"📄 CV generado: {job.title[:40]}"`
7. Capturar excepciones → guardar en `GeneratedCV.error`, emitir ERROR

### Prompts por defecto

**CV tailoring**:
```
Eres un experto en selección de personal. Adapta el siguiente CV para la oferta indicada,
destacando las habilidades y experiencias más relevantes. No inventes información.
Responde ÚNICAMENTE con el CV adaptado en formato Markdown.
```

**Carta de presentación**:
```
Eres un experto en selección de personal. Redacta una carta de presentación profesional
y personalizada para la oferta indicada, usando el perfil del CV como base.
Responde ÚNICAMENTE con la carta en formato Markdown, sin asunto ni encabezado de email.
```

---

## 3. Integración en providers

En cada provider, al final del bloque de notificación (solo para jobs que pasaron, es decir `not job.skip_reason`):

```python
# En el bucle de notificación, después de _persist():
if config.get("cv_generation_enabled", False) and not job.skip_reason:
    from cv_generator import generate_and_store
    generate_and_store(job, config, db_session=db_session, emit=emit)
```

---

## 4. Config defaults en `app.py` → `init_default_config()`

Añadir al bloque de defaults compartidos:

```python
defaults_cv = {
    "cv_generation_enabled": False,
    "cv_base_curriculum":    "",    # usuario pega su CV en Markdown
    "cv_tailoring_prompt":   "(prompt por defecto de cv_generator.py)",
    "cover_letter_prompt":   "(prompt por defecto de cv_generator.py)",
}
for k, v in defaults_cv.items():
    AppConfig.set(k, v)
```

---

## 5. Sección en `config.html`

Nueva tarjeta `<div class="card mb-3">` con header `📄 CV / Carta de presentación`:

| Campo | Tipo | Descripción |
|-------|------|-------------|
| `cv_generation_enabled` | bool/switch | Activar generación automática |
| `cv_base_curriculum` | textarea (10 filas) | CV base en Markdown |
| `cv_tailoring_prompt` | textarea (5 filas) | System prompt para adaptar CV |
| `cover_letter_prompt` | textarea (5 filas) | System prompt para carta |

---

## 6. Nuevas rutas en `app.py`

```python
GET  /cv/<job_id>            → cv.html   (renderiza CV + carta)
GET  /api/cv/<job_id>        → JSON      {"cv": "...", "cover_letter": "..."}
GET  /api/cv/<job_id>/download?doc=cv|cover_letter  → respuesta text/plain (descarga .md)
```

---

## 7. `templates/cv.html`

- Carga `marked.js` desde CDN (solo en esta página) para renderizar Markdown → HTML
- Dos pestañas Bootstrap: "CV adaptado" / "Carta de presentación"
- Botón de descarga por pestaña (`.md`)
- Breadcrumb: Ofertas → `{job.title}` → CV

---

## 8. `templates/jobs.html`

En cada fila de la tabla, añadir columna "CV":
```html
{% if job.cv %}
<a href="/cv/{{ job.job_id }}" class="btn btn-xs btn-outline-secondary">📄</a>
{% else %}—{% endif %}
```

Requiere eager-loading o `job.cv` relationship en la query de jobs (SQLAlchemy lazy load es suficiente).

---

## Verificación end-to-end

```
1. Ir a /config → sección "CV"
2. Pegar un CV en Markdown en "CV base"
3. Activar "Generación automática"
4. Guardar
5. Ejecutar un provider con matches conocidos
6. Ir a /jobs → fila con 📄 → clic → /cv/<id>
7. Ver CV adaptado y carta de presentación renderizados
8. Descargar como .md
```

---

## Notas de implementación

- La generación añade ~2 llamadas LLM por job match → con Ollama local, ~60-80 segundos extra por oferta
- Si `cv_base_curriculum` está vacío, se omite la generación (con WARNING en logs)
- `GeneratedCV` es `unique=True` por `job_id` → se sobreescribe en re-runs del mismo job
- No hay UI para regenerar manualmente (se puede añadir después)
- El modelo `GeneratedCV.job` relationship permite acceder a `job.cv` desde templates
