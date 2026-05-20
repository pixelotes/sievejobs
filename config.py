"""
config.py — Acceso centralizado a la configuración desde AppConfig (SQLite).

Cuando los providers corren dentro de Flask se usa esta función.
Cuando corren por CLI usan su propio dict local (CLI_CONFIG en los wrappers).
"""

import logging

log = logging.getLogger(__name__)


def get_config(source: str = None) -> dict:
    """
    Devuelve la configuración completa o filtrada por source.

    source=None  → toda la configuración (todas las claves de AppConfig)
    source="linkedin"  → claves con prefijo "linkedin_" + claves LLM compartidas
    """
    try:
        from models import AppConfig
        all_cfg = AppConfig.get_all()
    except Exception as e:
        log.warning(f"No se pudo leer AppConfig: {e}")
        return {}

    if source is None:
        return all_cfg

    # Claves compartidas entre todos los providers
    shared_keys = {
        "llm_base_url", "llm_api_key", "llm_model", "evaluation_prompt",
        "telegram_token", "telegram_chat_id",
        "applied_log_path",
        "scoring_positive", "scoring_negative",
        "candidate_seeking", "candidate_about", "candidate_skills",
        # CV generation (compartido entre todos los providers)
        "cv_generation_enabled", "cv_auto_generate_min_score",
        "cv_base_curriculum", "cv_tailoring_prompt", "cover_letter_prompt",
        "cv_default_template",
    }

    result = {k: v for k, v in all_cfg.items() if k in shared_keys}

    # Claves propias del provider (prefijo = source_id + "_")
    prefix = f"{source}_"
    for k, v in all_cfg.items():
        if k.startswith(prefix):
            result[k] = v

    return result
