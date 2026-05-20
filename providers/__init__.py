"""
providers/__init__.py — Auto-discovery y registro de JobProviders.

Cualquier fichero en este directorio que defina una subclase de JobProvider
con un atributo `source_id` queda registrado automáticamente en REGISTRY.
"""

import importlib
import pkgutil

from .base import JobProvider

REGISTRY: dict[str, type[JobProvider]] = {}


def _discover() -> None:
    for _, name, _ in pkgutil.iter_modules(__path__):
        if name in ("base", "linkedin"):
            continue
        mod = importlib.import_module(f".{name}", package=__name__)
        for attr in vars(mod).values():
            if (
                isinstance(attr, type)
                and issubclass(attr, JobProvider)
                and attr is not JobProvider
                and hasattr(attr, "source_id")
            ):
                REGISTRY[attr.source_id] = attr


_discover()


def get_provider(source_id: str) -> JobProvider:
    """Instancia y devuelve el provider para source_id."""
    if source_id not in REGISTRY:
        raise KeyError(f"Provider '{source_id}' no está registrado. "
                       f"Disponibles: {list(REGISTRY.keys())}")
    return REGISTRY[source_id]()
