"""Catálogo de ciudades argentinas para que el agente se expanda solo.

Está ordenado por tamaño y etiquetado, porque el tamaño de la ciudad es una
variable que conviene poder probar: la hipótesis razonable es que en los pueblos
chicos hay proporcionalmente más negocios sin web (menos competencia digital,
menos agencias locales), aunque haya menos negocios en total. El tablero de
`rendimiento.py` contesta eso con datos reales.

La lista se recorre de mayor a menor por defecto: primero el volumen conocido y
después la exploración. Se puede invertir con `--chicas` para probar la hipótesis
al revés.
"""

import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .logging_setup import get_logger

log = get_logger(__name__)

ARCHIVO_COORDS = Path(__file__).resolve().parent.parent / "ciudades_coords.json"
_COORDS: dict[str, tuple[float, float]] | None = None


class Tamanio(StrEnum):
    GRANDE = "grande"  # más de 500 mil habitantes
    MEDIANA = "mediana"  # entre 100 y 500 mil
    CHICA = "chica"  # menos de 100 mil


@dataclass(frozen=True)
class Ciudad:
    nombre: str  # tal cual se le pasa a Nominatim
    provincia: str
    tamanio: Tamanio

    @property
    def consulta(self) -> str:
        return f"{self.nombre}, {self.provincia}"


CIUDADES: list[Ciudad] = [
    # --- Grandes ---
    Ciudad("Córdoba", "Córdoba", Tamanio.GRANDE),
    Ciudad("Rosario", "Santa Fe", Tamanio.GRANDE),
    Ciudad("La Plata", "Buenos Aires", Tamanio.GRANDE),
    Ciudad("Mar del Plata", "Buenos Aires", Tamanio.GRANDE),
    Ciudad("San Miguel de Tucumán", "Tucumán", Tamanio.GRANDE),
    Ciudad("Salta", "Salta", Tamanio.GRANDE),
    Ciudad("Santa Fe", "Santa Fe", Tamanio.GRANDE),
    Ciudad("Corrientes", "Corrientes", Tamanio.GRANDE),
    Ciudad("Bahía Blanca", "Buenos Aires", Tamanio.GRANDE),
    Ciudad("Resistencia", "Chaco", Tamanio.GRANDE),
    Ciudad("Posadas", "Misiones", Tamanio.GRANDE),
    Ciudad("Neuquén", "Neuquén", Tamanio.GRANDE),
    Ciudad("Santiago del Estero", "Santiago del Estero", Tamanio.GRANDE),
    Ciudad("Paraná", "Entre Ríos", Tamanio.GRANDE),
    Ciudad("Mendoza", "Mendoza", Tamanio.GRANDE),
    Ciudad("San Juan", "San Juan", Tamanio.GRANDE),
    # --- Medianas ---
    Ciudad("Río Cuarto", "Córdoba", Tamanio.MEDIANA),
    Ciudad("Concordia", "Entre Ríos", Tamanio.MEDIANA),
    Ciudad("San Luis", "San Luis", Tamanio.MEDIANA),
    Ciudad("Formosa", "Formosa", Tamanio.MEDIANA),
    Ciudad("La Rioja", "La Rioja", Tamanio.MEDIANA),
    Ciudad("Río Gallegos", "Santa Cruz", Tamanio.MEDIANA),
    Ciudad("Comodoro Rivadavia", "Chubut", Tamanio.MEDIANA),
    Ciudad("San Carlos de Bariloche", "Río Negro", Tamanio.MEDIANA),
    Ciudad("Tandil", "Buenos Aires", Tamanio.MEDIANA),
    Ciudad("Olavarría", "Buenos Aires", Tamanio.MEDIANA),
    Ciudad("Pergamino", "Buenos Aires", Tamanio.MEDIANA),
    Ciudad("Junín", "Buenos Aires", Tamanio.MEDIANA),
    Ciudad("Villa María", "Córdoba", Tamanio.MEDIANA),
    Ciudad("San Rafael", "Mendoza", Tamanio.MEDIANA),
    Ciudad("San Nicolás de los Arroyos", "Buenos Aires", Tamanio.MEDIANA),
    Ciudad("Zárate", "Buenos Aires", Tamanio.MEDIANA),
    Ciudad("Campana", "Buenos Aires", Tamanio.MEDIANA),
    Ciudad("Necochea", "Buenos Aires", Tamanio.MEDIANA),
    Ciudad("Trelew", "Chubut", Tamanio.MEDIANA),
    Ciudad("Rafaela", "Santa Fe", Tamanio.MEDIANA),
    # --- Chicas (para probar la hipótesis del pueblo) ---
    Ciudad("Chivilcoy", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Mercedes", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Chascomús", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Dolores", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Berisso", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Ensenada", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Brandsen", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Cañuelas", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Lobos", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Navarro", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Saladillo", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Balcarce", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Azul", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Bragado", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Rojas", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Villa Gesell", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Pinamar", "Buenos Aires", Tamanio.CHICA),
    # --- El corredor norte de Buenos Aires ---
    # Small towns along the northern corridor, which the size-ordered catalog
    # was missing entirely.
    Ciudad("Baradero", "Buenos Aires", Tamanio.CHICA),
    Ciudad("San Pedro", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Ramallo", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Villa Ramallo", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Arrecifes", "Buenos Aires", Tamanio.CHICA),
    Ciudad("San Antonio de Areco", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Capitán Sarmiento", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Salto", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Colón", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Chacabuco", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Carmen de Areco", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Alberti", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Lima", "Buenos Aires", Tamanio.CHICA),
    Ciudad("Pilar", "Buenos Aires", Tamanio.MEDIANA),
    Ciudad("Luján", "Buenos Aires", Tamanio.MEDIANA),
    Ciudad("Escobar", "Buenos Aires", Tamanio.MEDIANA),
    Ciudad("Exaltación de la Cruz", "Buenos Aires", Tamanio.CHICA),
    Ciudad("San Andrés de Giles", "Buenos Aires", Tamanio.CHICA),
    # --- Del otro lado, sobre el mismo corredor ---
    Ciudad("Villa Constitución", "Santa Fe", Tamanio.CHICA),
    Ciudad("San Lorenzo", "Santa Fe", Tamanio.CHICA),
    Ciudad("Cañada de Gómez", "Santa Fe", Tamanio.CHICA),
    Ciudad("Carlos Paz", "Córdoba", Tamanio.CHICA),
    Ciudad("Alta Gracia", "Córdoba", Tamanio.CHICA),
    Ciudad("Esperanza", "Santa Fe", Tamanio.CHICA),
    Ciudad("Gualeguaychú", "Entre Ríos", Tamanio.CHICA),
    Ciudad("Concepción del Uruguay", "Entre Ríos", Tamanio.CHICA),
]

POR_NOMBRE = {c.nombre.lower(): c for c in CIUDADES}


def por_tamanio(tamanio: Tamanio) -> list[Ciudad]:
    return [c for c in CIUDADES if c.tamanio is tamanio]


def orden_de_exploracion(preferir_chicas: bool = False) -> list[Ciudad]:
    """Orden en que se van sumando ciudades nuevas.

    Si hay una ciudad base configurada (`CIUDAD_BASE` en el `.env`), la
    expansión se hace **en círculos hacia afuera desde ahí**: primero lo que
    tenés al lado, después lo que está lejos. Sin base configurada se vuelve al
    orden por tamaño, que es el que había antes.

    Closeness matters for selling, not for anything technical: a business in
    your own area is easier to visit and to talk to.
    """
    peso = {Tamanio.GRANDE: 0, Tamanio.MEDIANA: 1, Tamanio.CHICA: 2}
    if preferir_chicas:
        peso = {Tamanio.CHICA: 0, Tamanio.MEDIANA: 1, Tamanio.GRANDE: 2}

    base = _ciudad_base()
    if base is None:
        return sorted(CIUDADES, key=lambda c: (peso[c.tamanio], c.nombre))

    coords = _coordenadas()
    origen = coords.get(base.consulta)
    if origen is None:
        log.warning("No se pudo ubicar la ciudad base %r; se ordena por tamaño", base.consulta)
        return sorted(CIUDADES, key=lambda c: (peso[c.tamanio], c.nombre))

    def clave(c: Ciudad) -> tuple:
        punto = coords.get(c.consulta)
        if punto is None:
            # Las que no se pudieron ubicar van al final, no al principio: sin
            # coordenadas no hay forma de saber si están cerca.
            return (1, peso[c.tamanio], c.nombre)
        return (0, round(_km(origen, punto)), c.nombre)

    return sorted(CIUDADES, key=clave)


def _ciudad_base() -> Ciudad | None:
    from .config import get_config

    nombre = (get_config().ciudad_base or "").strip()
    if not nombre:
        return None
    clave = nombre.lower()
    for c in CIUDADES:
        if clave in (c.nombre.lower(), c.consulta.lower()):
            return c
    log.warning("CIUDAD_BASE=%r no está en el catálogo de ciudades", nombre)
    return None


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Distancia en km entre dos puntos (haversine)."""
    from math import asin, cos, radians, sin, sqrt

    lat1, lon1, lat2, lon2 = map(radians, (a[0], a[1], b[0], b[1]))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * asin(sqrt(h))


def _coordenadas() -> dict[str, tuple[float, float]]:
    """Lat/lon de cada ciudad, cacheadas en disco.

    Se geocodifican una sola vez y quedan guardadas: Nominatim pide no más de un
    request por segundo, y hacer 80 en cada expansión sería abusar de un
    servicio gratuito para calcular algo que no cambia nunca.
    """
    global _COORDS
    if _COORDS is not None:
        return _COORDS

    if ARCHIVO_COORDS.exists():
        _COORDS = {
            k: tuple(v) for k, v in json.loads(ARCHIVO_COORDS.read_text(encoding="utf-8")).items()
        }
    else:
        _COORDS = {}
    return _COORDS


def guardar_coordenadas(coords: dict[str, tuple[float, float]]) -> None:
    global _COORDS
    ARCHIVO_COORDS.write_text(
        json.dumps({k: list(v) for k, v in sorted(coords.items())}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    _COORDS = dict(coords)


async def completar_coordenadas() -> int:
    """Geocodifica las ciudades que todavía no tienen coordenadas. Devuelve cuántas."""
    from .prospeccion.geo import geocodificar

    coords = dict(_coordenadas())
    faltan = [c for c in CIUDADES if c.consulta not in coords]
    for ciudad in faltan:
        try:
            zona = await geocodificar(ciudad.consulta)
        except Exception as e:  # noqa: BLE001 - una ciudad que no resuelve no corta el resto
            log.warning("No se pudo ubicar %s: %s", ciudad.consulta, e)
            continue
        coords[ciudad.consulta] = (
            (zona.lat_min + zona.lat_max) / 2,
            (zona.lon_min + zona.lon_max) / 2,
        )
    guardar_coordenadas(coords)
    return len(coords) - (len(CIUDADES) - len(faltan))
