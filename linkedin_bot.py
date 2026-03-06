"""
linkedin_bot.py — CLI wrapper para el provider LinkedIn.

USO:
    python linkedin_bot.py --once
    python linkedin_bot.py --once --dry-run
    python linkedin_bot.py --once --no-apply
"""

import argparse
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("linkedin_bot.log", encoding="utf-8"),
    ],
)

# Configuración por defecto para uso CLI (sin Flask ni DB)
CLI_CONFIG = {
    "llm_base_url":  "http://localhost:11434/v1",
    "llm_api_key":   "ollama",
    "llm_model":     "llama3.1:8b",
    "evaluation_prompt": """
Eres un asistente que evalúa ofertas de empleo en ciberseguridad y IT.
Mis criterios son:
- Área: ciberseguridad, redes, pentesting, blue team, SOC, IT management, sistemas
- Ubicación aceptable: presencial en Castellón o Valencia, o remoto/híbrido en España
- Experiencia requerida: máximo 3 años (para gestión IT puedo ser más flexible)
- Tecnologías valoradas: Wireshark, Metasploit, SIEM, firewalls, Linux, MikroTik, VPN
- DESCARTAR si: solo desarrollo sin seguridad, >5 años de exp, fuera de España sin remoto.

Responde ÚNICAMENTE con JSON: {"score": <0-10>, "go": <true|false>, "reason": "<frase corta>"}
""",
    "linkedin_search_urls": "\n".join([
        "https://www.linkedin.com/jobs/search/?keywords=ciberseguridad+OR+cybersecurity+OR+soc+OR+pentesting&location=Spain&geoId=105646813&f_TPR=r7200",
        "https://www.linkedin.com/jobs/search/?keywords=head+of+IT+OR+it+manager+OR+responsable+IT&location=Spain&geoId=105646813&f_TPR=r7200",
        "https://www.linkedin.com/jobs/search/?keywords=administrador+sistemas+OR+redes+OR+network+security&location=Valencia+OR+Castellon&geoId=105646813&f_TPR=r7200",
    ]),
    "linkedin_det_skip_below":       -3,
    "linkedin_notify_min_score":      5,
    "linkedin_apply_min_score":       7,
    "linkedin_easy_apply_enabled":    False,
    "linkedin_email":                 "",
    "linkedin_password":              "",
    "linkedin_easy_apply_cover_note": (
        "Estoy muy interesado en esta posición. Tengo formación en ciberseguridad "
        "y experiencia práctica en redes, Linux y seguridad de sistemas."
    ),
    "applied_log_path":   "applied_jobs.json",
    "telegram_token":     "",
    "telegram_chat_id":   "",
}


def main() -> None:
    parser = argparse.ArgumentParser(description="LinkedIn Job Bot")
    parser.add_argument("--once",     action="store_true", help="Un ciclo y sale")
    parser.add_argument("--dry-run",  action="store_true", help="No notifica ni aplica")
    parser.add_argument("--no-apply", action="store_true", help="Notifica pero no Easy Apply")
    args = parser.parse_args()

    from providers.linkedin import LinkedInProvider

    config = {
        **CLI_CONFIG,
        "dry_run":  args.dry_run,
        "no_apply": args.no_apply,
    }

    provider = LinkedInProvider()

    if args.once or True:   # en CLI siempre modo "once"; el daemon lo gestiona APScheduler
        stats = provider.run_once(
            config=config,
            log_callback=lambda msg, level="INFO": print(f"[{level}] {msg}"),
        )
        print(f"\nResultado: {stats}")


if __name__ == "__main__":
    main()
