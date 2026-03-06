"""
providers/base.py — Clase base para todos los providers de ofertas de empleo.
"""

from abc import ABC, abstractmethod


class JobProvider(ABC):
    """
    Interfaz que todo provider debe implementar.
    Basta con crear providers/<nombre>.py con una subclase de JobProvider
    para que quede registrado automáticamente en el REGISTRY.
    """

    source_id: str       # identificador único: "tecnoempleo" | "linkedin" | ...
    display_name: str    # nombre legible para la UI

    @abstractmethod
    def run_once(
        self,
        config: dict,
        db_session=None,
        log_callback=None,
    ) -> dict:
        """
        Ejecuta un ciclo completo: fetch → score → llm → notify → (apply).

        Parámetros:
            config:       dict con toda la configuración relevante para este provider.
            db_session:   sesión SQLAlchemy. Si es None el provider usa JSON fallback.
            log_callback: callable(msg: str, level: str = "INFO") para redirigir
                          logs a SocketIO cuando corre en modo web.

        Devuelve:
            {"found": int, "notified": int, "applied": int, "errors": int}
        """

    @classmethod
    @abstractmethod
    def config_schema(cls) -> list[dict]:
        """
        Define los campos de configuración del provider para auto-generar el
        formulario en la UI y poblar AppConfig con valores por defecto.

        Cada campo es un dict con las siguientes claves:
            key:         str   — clave en AppConfig
            label:       str   — etiqueta visible en el formulario
            type:        str   — "text" | "password" | "url" | "textarea" |
                                 "int" | "bool" | "slider"
            default:     any   — valor por defecto
            section:     str   — nombre del <fieldset> en config.html
            description: str   — help text opcional (puede omitirse)
        """
