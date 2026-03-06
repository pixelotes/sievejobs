"""
tecnoempleo_bot.py — CLI wrapper para el provider Tecnoempleo.

USO:
    python tecnoempleo_bot.py --url "https://www.tecnoempleo.com/..." --dry-run
    python tecnoempleo_bot.py --url "..." --no-detail
"""

import argparse
import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

# Configuración por defecto para uso CLI (sin Flask ni DB)
CLI_CONFIG = {
    "llm_base_url":                 "http://localhost:11434/v1",
    "llm_api_key":                  "ollama",
    "llm_model":                    "qwen2.5-coder:3b",
    "evaluation_prompt": """
Eres un asistente que evalúa ofertas de empleo en ciberseguridad.
Mis criterios son:
- Área: ciberseguridad, redes, pentesting, blue team, SOC, seguridad de sistemas
- Ubicación aceptable: presencial en Castellón o Valencia, o remoto/híbrido en España
- Experiencia requerida: máximo 2 años (soy recién titulado)
- Tecnologías valoradas: Wireshark, Metasploit, SIEM, firewalls, Linux, MikroTik, VPN
- DESCARTAR si: solo desarrollo sin seguridad, >3 años de exp, fuera de España sin remoto.

Responde ÚNICAMENTE con JSON: {"score": <0-10>, "go": <true|false>, "reason": "<frase corta>"}
""",
    "tecnoempleo_det_skip_below":    -3,
    "tecnoempleo_preview_min_score":  4,
    "tecnoempleo_apply_min_score":    7,
    "tecnoempleo_delay":              4,
    "tecnoempleo_apply_enabled":      False,
    "tecnoempleo_email":              "",
    "tecnoempleo_password":           "",
    "applied_log_path":               "applied_jobs.json",
    "telegram_token":                 "",
    "telegram_chat_id":               "",
}


def main() -> None:
    parser = argparse.ArgumentParser(description="Tecnoempleo Job Bot")
    parser.add_argument("--url",       required=True,       help="URL de búsqueda con filtros")
    parser.add_argument("--dry-run",   action="store_true", help="Evalúa pero NO aplica")
    parser.add_argument("--no-detail", action="store_true", help="Omite scraping de detalle")
    args = parser.parse_args()

    from providers.tecnoempleo import TecnoempleoProvider

    config = {
        **CLI_CONFIG,
        "tecnoempleo_search_url": args.url,
        "dry_run":                args.dry_run,
        "no_detail":              args.no_detail,
    }

    stats = TecnoempleoProvider().run_once(
        config=config,
        log_callback=lambda msg, level="INFO": print(f"[{level}] {msg}"),
    )
    print(f"\nResultado: {stats}")


if __name__ == "__main__":
    main()
