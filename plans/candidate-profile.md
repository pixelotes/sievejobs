# Plan: Página de perfil de candidato

## Contexto

Actualmente la LLM evalúa ofertas sin saber nada del candidato: solo recibe la
descripción del puesto y un system prompt genérico. Añadir el perfil del candidato
(qué busca, experiencia, skills) como contexto mejora drásticamente la calidad de
la evaluación — especialmente para filtrar ofertas por ubicación, rol y experiencia.

El perfil se guarda en `AppConfig` y se inyecta automáticamente en el system prompt
de todas las llamadas a `evaluate_llm`.

---

## Ficheros a crear / modificar

| Fichero | Cambio |
|---------|--------|
| `job_common.py` | + `build_evaluation_prompt(config)` helper |
| `providers/tecnoempleo.py` | usar `build_evaluation_prompt` en lugar de raw `config.get("evaluation_prompt")` |
| `providers/linkedin.py` | ídem |
| `providers/infojobs.py` | ídem |
| `app.py` | + ruta `GET/POST /candidate` + defaults en `init_default_config()` |
| `templates/candidate.html` | NUEVO |
| `templates/base.html` | + enlace "👤 Perfil" en sidebar |

---

## 1. `build_evaluation_prompt(config)` en `job_common.py`

Nueva función pública que reemplaza el `config.get("evaluation_prompt", "")` suelto
que usan los tres providers:

```python
def build_evaluation_prompt(config: dict) -> str:
    """
    Combina el system prompt de evaluación con el perfil del candidato.
    Si no hay perfil configurado, devuelve solo el evaluation_prompt base.
    """
    base = config.get("evaluation_prompt", "").strip()

    parts = []
    seeking = config.get("candidate_seeking", "").strip()
    about   = config.get("candidate_about",   "").strip()
    skills  = config.get("candidate_skills",  [])   # lista de strings

    if seeking or about or skills:
        parts.append("\n\n---\nPERFIL DEL CANDIDATO (úsalo para evaluar el encaje):")
        if seeking:
            parts.append(f"\n¿Qué busca?\n{seeking}")
        if about:
            parts.append(f"\nSobre el candidato:\n{about}")
        if skills:
            parts.append(f"\nSkills: {', '.join(skills)}")

    return base + "".join(parts)
```

### Cambio en providers (los tres)

```python
# Antes:
system_prompt = config.get("evaluation_prompt", "")

# Después:
from job_common import build_evaluation_prompt
system_prompt = build_evaluation_prompt(config)
```

Un cambio de una línea en cada provider, sin tocar `evaluate_llm`.

---

## 2. AppConfig defaults en `app.py → init_default_config()`

```python
defaults_candidate = {
    "candidate_seeking": "",
    "candidate_about":   "",
    "candidate_skills":  [],   # JSON array
}
for k, v in defaults_candidate.items():
    AppConfig.set(k, v)
```

---

## 3. Ruta `/candidate` en `app.py`

```python
@app.route("/candidate", methods=["GET"])
def candidate_view():
    current = AppConfig.get_all()
    return render_template("candidate.html", current=current)

@app.route("/candidate", methods=["POST"])
def candidate_save():
    AppConfig.set("candidate_seeking", request.form.get("candidate_seeking", "").strip())
    AppConfig.set("candidate_about",   request.form.get("candidate_about",   "").strip())
    # Skills llegan como JSON string desde el campo hidden
    import json as _json
    raw_skills = request.form.get("candidate_skills_json", "[]")
    try:
        skills = [s.strip() for s in _json.loads(raw_skills) if s.strip()]
    except Exception:
        skills = []
    AppConfig.set("candidate_skills", skills)
    return redirect(url_for("candidate_view", saved=1))
```

---

## 4. `templates/candidate.html`

### Estructura de la página

```
┌─────────────────────────────────────────────────────────┐
│  ¿Qué estás buscando?                          [card]   │
│  ┌───────────────────────────────────────────────────┐  │
│  │ textarea (5 filas)                               │  │
│  └───────────────────────────────────────────────────┘  │
│                                                         │
│  Sobre mí                                      [card]   │
│  ┌───────────────────────────────────────────────────┐  │
│  │ textarea (5 filas)                               │  │
│  └───────────────────────────────────────────────────┘  │
│                                                         │
│  Mis skills                                    [card]   │
│  ┌───────────────────────────────────────────────────┐  │
│  │ [Linux ×] [Windows ×] [ISO27001 ×]  [+] input   │  │
│  └───────────────────────────────────────────────────┘  │
│                                                         │
│  Vista previa del prompt ▼ (collapsible)       [card]   │
│  ┌───────────────────────────────────────────────────┐  │
│  │ (muestra cómo quedará el system prompt completo) │  │
│  └───────────────────────────────────────────────────┘  │
│                                                         │
│  [💾 Guardar perfil]  (sticky bottom)                   │
└─────────────────────────────────────────────────────────┘
```

### Skills badge input (JS vanilla, ~30 líneas)

```javascript
// Carga initial desde AppConfig (pasado como JSON en template)
let _skills = {{ current.get('candidate_skills', []) | tojson }};

function renderSkills() {
  const c = document.getElementById('skills-badges');
  c.innerHTML = '';
  _skills.forEach((s, i) => {
    const b = document.createElement('span');
    b.className = 'badge bg-secondary me-1 mb-1';
    b.style.cursor = 'pointer';
    b.textContent = s + ' ×';
    b.onclick = () => { _skills.splice(i, 1); renderSkills(); syncHidden(); };
    c.appendChild(b);
  });
  syncHidden();
}

function addSkill() {
  const inp = document.getElementById('skill-input');
  const val = inp.value.trim();
  if (val && !_skills.includes(val)) { _skills.push(val); renderSkills(); }
  inp.value = '';
  inp.focus();
}

function syncHidden() {
  document.getElementById('candidate_skills_json').value = JSON.stringify(_skills);
}

// Enter en el input también añade
document.getElementById('skill-input').addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); addSkill(); }
});

renderSkills();
```

El campo `<input type="hidden" name="candidate_skills_json">` transporta el array
como JSON al POST.

### Vista previa del prompt (collapsible Bootstrap)

```html
<div class="accordion mb-3">
  <div class="accordion-item">
    <h2 class="accordion-header">
      <button class="accordion-button collapsed" type="button"
              data-bs-toggle="collapse" data-bs-target="#prompt-preview">
        Vista previa del prompt completo
      </button>
    </h2>
    <div id="prompt-preview" class="accordion-collapse collapse">
      <div class="accordion-body">
        <pre class="small" id="preview-text" style="white-space:pre-wrap;"></pre>
      </div>
    </div>
  </div>
</div>
```

La preview se genera en JS leyendo los valores de los textarea + skills en tiempo real
(sin llamada al servidor).

---

## 5. Sidebar en `base.html`

```html
<a href="/candidate" class="nav-link {{ 'active' if p == '/candidate' }}">👤 Perfil</a>
```

Añadir entre Configuración y Logs.

---

## Cómo queda el system prompt resultante

Con el perfil del ejemplo del usuario, `build_evaluation_prompt(config)` devuelve:

```
Eres un asistente que evalúa ofertas de empleo en ciberseguridad.
Responde ÚNICAMENTE con JSON: {"score": <0-10>, "go": <true|false>, "reason": "<frase corta>"}

---
PERFIL DEL CANDIDATO (úsalo para evaluar el encaje):

¿Qué busca?
Busco un puesto de gestión como responsable de TI, head of IT o similar. También
consideraría puestos de gestión de compliance o CISO. No quiero puestos de
desarrollador. Acepto puestos en remoto en toda España o en el extranjero, híbridos
dentro de la provincia de Valencia o presenciales en Valencia ciudad y alrededores.

Sobre el candidato:
Tengo 10 años de experiencia como responsable de TI, y he tocado tecnologías X e Y.

Skills: Linux, Windows, ISO27001, Ciberseguridad, DevSecOps
```

---

## Verificación

```
1. python run.py
2. Abrir /candidate
3. Rellenar las tres secciones y guardar
4. Expandir "Vista previa del prompt" → confirmar que aparece el perfil
5. Ejecutar un provider (ej. Tecnoempleo)
6. En los logs: las evaluaciones LLM ahora mencionan ubicación, rol, etc.
7. Verificar que el reason del LLM refleja criterios del perfil
   ej. "No encaja: requiere presencialidad en Madrid"
```

---

## Notas

- **Retrocompatible**: si el perfil está vacío, `build_evaluation_prompt` devuelve
  solo el `evaluation_prompt` base, igual que antes
- **Sin cambios en `evaluate_llm`**: toda la lógica de prompt-building es externa
- **Skills vacíos**: si no hay skills, esa línea no se añade al prompt
- El `DeterministicScorer` sigue funcionando igual; el perfil solo afecta a la LLM
