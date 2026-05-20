"""
job_common.py  —  Abstracciones compartidas entre tecnoempleo_bot y linkedin_bot
=================================================================================
Contiene: Job, AppliedJobsLog, DeterministicScorer, evaluate_llm
"""

import html as _html_lib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from openai import OpenAI

log = logging.getLogger(__name__)


# ══════════════════════════════════════════════════════════════
#  MODELO DE DATOS
# ══════════════════════════════════════════════════════════════
@dataclass
class Job:
    job_id:         str             # ID único (rf-XXX en Tecnoempleo, numérico en LinkedIn)
    title:          str
    company:        str
    location:       str
    url:            str
    source:         str             = "unknown"   # "tecnoempleo" | "linkedin"
    tags:           list[str]       = field(default_factory=list)
    is_urgent:      bool            = False
    has_salary:     bool            = False
    is_easy_apply:  bool            = False       # LinkedIn Easy Apply
    date_str:       str             = ""
    preview_text:   str             = ""
    full_desc:      str             = ""
    # Scorer determinista
    det_score:      int             = 0
    # Evaluación LLM preview
    preview_score:  Optional[int]   = None
    preview_go:     Optional[bool]  = None
    preview_reason: str             = ""
    # Evaluación LLM detalle
    final_score:    Optional[int]   = None
    final_go:       Optional[bool]  = None
    final_reason:   str             = ""
    applied:        bool            = False
    notified:       bool            = False
    skip_reason:    str             = ""


# ══════════════════════════════════════════════════════════════
#  PERSISTENCIA  —  idempotencia entre ejecuciones
# ══════════════════════════════════════════════════════════════
class AppliedJobsLog:
    """
    JSON plano que actúa como registro de IDs procesados.
    Escritura inmediata tras cada acción → seguro ante crashes.
    Compatible con múltiples fuentes (Tecnoempleo + LinkedIn).
    """

    def __init__(self, path: str = "applied_jobs.json"):
        self.path = Path(path)
        self._data: dict = self._load()

    def _load(self) -> dict:
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))
        return {}

    def _save(self) -> None:
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def already_applied(self, job_id: str) -> bool:
        return job_id in self._data

    def mark_applied(self, job: Job) -> None:
        """Registra aplicación y persiste inmediatamente."""
        self._data[job.job_id] = {
            "title":      job.title,
            "company":    job.company,
            "source":     job.source,
            "url":        job.url,
            "score":      job.final_score,
            "applied":    job.applied,
            "notified":   job.notified,
            "applied_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self._save()
        log.info(f"Registrado: [{job.source}] {job.job_id} — {job.title}")

    def summary(self) -> str:
        total    = len(self._data)
        applied  = sum(1 for v in self._data.values() if v.get("applied"))
        notified = sum(1 for v in self._data.values() if v.get("notified") and not v.get("applied"))
        return f"{total} en historial ({applied} aplicados, {notified} solo notificados)"


# ══════════════════════════════════════════════════════════════
#  SCORER DETERMINISTA
# ══════════════════════════════════════════════════════════════
_POSITIVE: list[tuple[str, int]] = [
    ("ciberseguridad",      5),
    ("cybersecurity",       5),
    ("pentesting",          5),
    ("pen testing",         5),
    ("hacking ético",       5),
    ("ethical hacking",     5),
    ("red team",            4),
    ("blue team",           4),
    ("soc",                 4),
    ("soc analyst",         4),
    ("siem",                3),
    ("firewall",            3),
    ("seguridad",           3),
    ("security",            3),
    ("wireshark",           3),
    ("metasploit",          3),
    ("vulnerability",       3),
    ("owasp",               3),
    ("dvwa",                3),
    ("vpn",                 2),
    ("linux",               2),
    ("redes",               2),
    ("network",             2),
    ("ids",                 2),
    ("ips",                 2),
    ("mikrotik",            2),
    ("junior",              2),
    ("recién titulado",     3),
    ("entry level",         3),
    ("grad",                2),
    ("prácticas",           1),
    ("becario",             1),
    ("head of it",          4),   # el caso que te perdiste
    ("it manager",          2),
    ("sistemas",            2),
]

_NEGATIVE: list[tuple[str, int]] = [
    # Experiencia excesiva
    ("10 años",             -8),
    ("8 años",              -6),
    ("7 años",              -5),
    ("6 años",              -4),
    ("5 años",              -3),
    ("10 years",            -8),
    ("8 years",             -6),
    ("7 years",             -5),
    ("mínimo 5",            -4),
    ("minimum 5",           -4),
    # Roles fuera de alcance
    ("director",            -4),
    ("vp of",               -4),
    ("chief",               -4),
    ("lead developer",      -3),
    # Tecnologías irrelevantes
    ("sap",                 -3),
    ("cobol",               -4),
    ("salesforce",          -2),
    ("erp",                 -2),
    # Desarrollo puro sin seguridad
    ("frontend developer",  -3),
    ("react developer",     -3),
    ("angular developer",   -3),
    ("data scientist",      -3),
    ("machine learning",    -2),
]

_MULTIPLIERS: dict[str, float] = {
    "is_urgent":    1.10,
    "has_salary":   1.10,
    "is_remote":    1.15,
    "is_easy_apply":1.05,   # LinkedIn Easy Apply → menor fricción
}


class DeterministicScorer:

    def __init__(self, config: dict | None = None):
        """
        Si se pasa config, usa scoring_positive/scoring_negative de AppConfig.
        Fallback a los hardcoded si las listas están vacías o no hay config.
        """
        pos = (config or {}).get("scoring_positive", [])
        neg = (config or {}).get("scoring_negative", [])
        self._positive = [tuple(p) for p in pos] if pos else _POSITIVE
        self._negative = [tuple(n) for n in neg] if neg else _NEGATIVE

    def score(self, job: Job) -> int:
        text = (
            f"{job.title} {job.company} {job.location} "
            f"{job.preview_text} {' '.join(job.tags)}"
        ).lower()

        points = 0
        for keyword, pts in self._positive:
            if keyword in text:
                points += pts
        for keyword, pts in self._negative:
            if keyword in text:
                points += pts

        multiplier = 1.0
        if job.is_urgent:
            multiplier *= _MULTIPLIERS["is_urgent"]
        if job.has_salary:
            multiplier *= _MULTIPLIERS["has_salary"]
        if job.is_easy_apply:
            multiplier *= _MULTIPLIERS["is_easy_apply"]
        if any(w in job.location.lower() for w in ("remoto", "remote", "híbrido", "hybrid")):
            multiplier *= _MULTIPLIERS["is_remote"]

        return int(round(points * multiplier))


# ══════════════════════════════════════════════════════════════
#  EVALUACIÓN LLM
# ══════════════════════════════════════════════════════════════
def evaluate_llm(
    job: Job,
    llm: OpenAI,
    system_prompt: str,
    model: str,
    use_full_desc: bool = False,
) -> tuple[int, bool, str]:
    """
    Evalúa una oferta con la LLM configurada.
    Devuelve (score, go, reason). No modifica el job directamente.
    """
    desc = job.full_desc if (use_full_desc and job.full_desc) else job.preview_text

    user_msg = (
        f"Título:         {job.title}\n"
        f"Empresa:        {job.company}\n"
        f"Localización:   {job.location}\n"
        f"Fuente:         {job.source}\n"
        f"Urgente:        {'Sí' if job.is_urgent else 'No'}\n"
        f"Easy Apply:     {'Sí' if job.is_easy_apply else 'No/N.A.'}\n"
        f"Salario:        {'Indicado' if job.has_salary else 'No indicado'}\n"
        f"Tecnologías:    {', '.join(job.tags) or 'No especificadas'}\n"
        f"Score previo:   {job.det_score} (scorer determinista)\n"
        f"URL:            {job.url}\n\n"
        f"Descripción:\n{desc[:4000]}"
    )

    try:
        resp = llm.chat.completions.create(
            model    = model,
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user",   "content": user_msg},
            ],
            temperature = 0.1,
        )
        raw = resp.choices[0].message.content.strip()
        raw = raw.replace("```json", "").replace("```", "").strip()
        data = json.loads(raw)
        return int(data.get("score", 0)), bool(data.get("go", False)), str(data.get("reason", ""))

    except Exception as e:
        log.warning(f"Error LLM '{job.title}': {e}")
        return 0, False, f"Error LLM: {e}"


# ══════════════════════════════════════════════════════════════
#  PROMPT BUILDER
# ══════════════════════════════════════════════════════════════
def _strip_html(text: str) -> str:
    """Convierte HTML básico de editor WYSIWYG a texto plano."""
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'</p>|</div>|</li>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'<[^>]+>', '', text)
    text = _html_lib.unescape(text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def build_evaluation_prompt(config: dict) -> str:
    """
    Combina el system prompt de evaluación con el perfil del candidato.
    Si no hay perfil configurado, devuelve solo el evaluation_prompt base.
    """
    base = config.get("evaluation_prompt", "").strip()

    parts = []
    seeking = _strip_html(config.get("candidate_seeking", ""))
    about   = _strip_html(config.get("candidate_about",   ""))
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


# ══════════════════════════════════════════════════════════════
#  UTILIDADES
# ══════════════════════════════════════════════════════════════
def extract_id_from_url(url: str, pattern: str) -> Optional[str]:
    """Extrae un ID de una URL dado un patrón regex."""
    match = re.search(pattern, url)
    return match.group(1) if match else None
