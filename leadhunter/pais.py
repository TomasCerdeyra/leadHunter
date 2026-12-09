"""The country to search in: chosen in the panel, or PAIS in the `.env`.

Empty means every country: a city is looked up everywhere and the panel lists
the matches of each one. A country narrows the search to it, so the options
are fewer and come back faster.

What the panel saves wins over the `.env`, the same rule as the Google caps
(`cuota.py`). "Every country" chosen in the panel is saved too, as `TODOS`, so
it can win over a PAIS set in the `.env`.
"""

import phonenumbers

from .config import get_config
from .db import get_ajuste, sesion
from .logging_setup import get_logger
from .models import Ajuste

log = get_logger(__name__)

AJUSTE_PAIS = "pais_de_busqueda"
TODOS = "*"


def paises_validos() -> list[str]:
    """Every country code there is (the ones phone numbers are known for)."""
    return sorted(phonenumbers.SUPPORTED_REGIONS)


def _guardado() -> str:
    try:
        return get_ajuste(AJUSTE_PAIS)
    except Exception as e:  # noqa: BLE001 - without a database the .env still says it
        log.debug("No se pudo leer el país elegido en el panel: %s", e)
        return ""


def pais_de_busqueda() -> str:
    """The country code to search in ("AR"), or "" for every country."""
    guardado = _guardado()
    if guardado == TODOS:
        return ""
    return guardado or get_config().pais


def pais_desde_panel() -> bool:
    return bool(_guardado())


def guardar_pais(pais: str) -> str:
    """Saves the panel's choice: a country code, or "" for every country."""
    codigo = pais.strip().upper()
    if codigo and codigo not in phonenumbers.SUPPORTED_REGIONS:
        raise ValueError(f"No existe el país «{pais}». Va el código de dos letras, como AR o UY.")
    with sesion() as s:
        fila = s.get(Ajuste, AJUSTE_PAIS)
        valor = codigo or TODOS
        if fila is None:
            s.add(Ajuste(clave=AJUSTE_PAIS, valor=valor))
        else:
            fila.valor = valor
    log.info("País de búsqueda desde el panel: %s", codigo or "todos")
    return codigo


def borrar_pais() -> None:
    """Forgets the panel's choice: PAIS in the `.env` rules again."""
    with sesion() as s:
        fila = s.get(Ajuste, AJUSTE_PAIS)
        if fila is not None:
            s.delete(fila)
