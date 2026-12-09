"""Geocodificación de ciudades y grillado de zonas.

El grillado existe por una limitación concreta de la Places API: una búsqueda
devuelve **60 resultados como máximo** (3 páginas de 20), sin importar cuántos
negocios haya. Pedir "gimnasios en Buenos Aires" te da 60 y listo. Para levantar
volumen de verdad hay que partir la ciudad en celdas chicas y buscar en cada una,
subdividiendo las que se saturan.

Overpass no tiene ese techo, así que ahí el grillado no se usa.
"""

import asyncio
import math
import time
from dataclasses import dataclass

import httpx

from ..logging_setup import get_logger
from .base import Zona

log = get_logger(__name__)

NOMINATIM = "https://nominatim.openstreetmap.org/search"

# La política de uso de Nominatim pide User-Agent identificable y 1 request/seg.
USER_AGENT = "LeadHunter/0.1 (prospeccion local; contacto via github)"
_candado_nominatim = asyncio.Lock()
# When the last request left (time.monotonic), to keep them a second apart.
_ultimo_pedido = 0.0

METROS_POR_GRADO_LAT = 111_320.0


def _metros_por_grado_lon(lat: float) -> float:
    return METROS_POR_GRADO_LAT * math.cos(math.radians(lat))


# Place types Nominatim gives for a town or city, in the order a name is read.
CLAVES_DE_LOCALIDAD = ("city", "town", "village", "municipality", "hamlet", "suburb", "county")

# Nominatim's policy forbids asking the same thing over and over: a search the
# panel already made is answered from here.
_lugares_en_memoria: dict[tuple[str, str], list["Lugar"]] = {}


@dataclass(frozen=True)
class Lugar:
    """One answer to "where is this?": what to show, its country and its box."""

    nombre: str  # "Rosario, Santa Fe, Argentina"
    pais: str  # ISO code, "AR"
    caja: tuple[float, float, float, float]  # south, west, north, east


def _lugar(d: dict) -> Lugar:
    """The place's own name first, then where it is: a neighbourhood shows the
    city it belongs to, never only that city's name."""
    direccion = d.get("address") or {}
    localidad = next((direccion[k] for k in CLAVES_DE_LOCALIDAD if direccion.get(k)), None)
    partes = [d.get("name") or localidad or d.get("display_name", "").split(",")[0]]
    for parte in (localidad, direccion.get("state"), direccion.get("country")):
        if parte and parte not in partes:
            partes.append(parte)
    # Nominatim gives boundingbox as [south, north, west, east], in strings.
    sur, norte, oeste, este = (float(x) for x in d["boundingbox"])
    return Lugar(
        nombre=", ".join(p.strip() for p in partes if p),
        pais=(direccion.get("country_code") or "").upper(),
        caja=(sur, oeste, norte, este),
    )


async def buscar_lugares(texto: str, pais: str | None = None, limite: int = 5) -> list[Lugar]:
    """The places that `texto` can be, each with its country.

    `pais` limits the search to that country; None takes the PAIS setting, and
    an empty one searches the whole world. One request per search: the policy
    of Nominatim forbids searching letter by letter, so the panel asks once
    the name is written.
    """
    from ..pais import pais_de_busqueda

    if pais is None:
        pais = pais_de_busqueda()
    clave = (" ".join(texto.lower().split()), pais.lower())
    if not clave[0]:
        return []
    if clave in _lugares_en_memoria:
        return _lugares_en_memoria[clave]

    params = {
        "q": texto.strip(),
        "format": "jsonv2",
        "addressdetails": 1,
        "limit": limite,
        "accept-language": "es",  # "Filipinas", not "Philippines"
        # Towns and cities only. Without it "Rosa" brings streets called Rosa,
        # and sweeping one would sweep a single street.
        "featureType": "settlement",
    }
    if pais:
        params["countrycodes"] = pais.lower()
    global _ultimo_pedido
    async with _candado_nominatim:
        # One request per second, as Nominatim asks: the wait goes before the
        # next request, so a search is answered as soon as it arrives.
        espera = 1.0 - (time.monotonic() - _ultimo_pedido)
        if espera > 0:
            await asyncio.sleep(espera)
        try:
            async with httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT}) as cliente:
                r = await cliente.get(NOMINATIM, params=params)
                r.raise_for_status()
                datos = r.json()
        finally:
            _ultimo_pedido = time.monotonic()

    lugares: list[Lugar] = []
    for d in datos:
        lugar = _lugar(d)
        if lugar.nombre not in {x.nombre for x in lugares}:
            lugares.append(lugar)
    _lugares_en_memoria[clave] = lugares
    return lugares


async def geocodificar(ciudad: str, pais: str = "") -> Zona:
    """Convierte 'La Plata' en una caja delimitadora usando Nominatim (gratis).

    Con `pais` vacío busca en todo el mundo; la zona trae el país del lugar
    encontrado.
    """
    lugares = await buscar_lugares(ciudad, pais, limite=1)
    if not lugares:
        donde = f" en {pais}" if pais else ""
        raise ValueError(f"No se encontró la ciudad {ciudad!r}{donde}")

    lugar = lugares[0]
    zona = Zona(ciudad, *lugar.caja, pais=lugar.pais)
    log.info("Geocodificado %r -> %s (%s)", ciudad, zona, lugar.nombre)
    return zona


def superficie_km2(zona: Zona) -> float:
    alto = (zona.lat_max - zona.lat_min) * METROS_POR_GRADO_LAT
    lat_media = (zona.lat_max + zona.lat_min) / 2
    ancho = (zona.lon_max - zona.lon_min) * _metros_por_grado_lon(lat_media)
    return (alto * ancho) / 1_000_000


def dividir_en_celdas(zona: Zona, lado_m: float = 2000.0) -> list[Zona]:
    """Parte la zona en celdas cuadradas de ~lado_m metros.

    Cada celda después se convierte en un círculo para la Places API.
    """
    lat_media = (zona.lat_max + zona.lat_min) / 2
    paso_lat = lado_m / METROS_POR_GRADO_LAT
    paso_lon = lado_m / _metros_por_grado_lon(lat_media)

    celdas: list[Zona] = []
    lat = zona.lat_min
    fila = 0
    while lat < zona.lat_max:
        lon = zona.lon_min
        col = 0
        while lon < zona.lon_max:
            celdas.append(
                Zona(
                    nombre=f"{zona.nombre}#{fila}-{col}",
                    lat_min=lat,
                    lon_min=lon,
                    lat_max=min(lat + paso_lat, zona.lat_max),
                    lon_max=min(lon + paso_lon, zona.lon_max),
                )
            )
            lon += paso_lon
            col += 1
        lat += paso_lat
        fila += 1

    log.debug("Zona %s dividida en %d celdas de %.0fm", zona.nombre, len(celdas), lado_m)
    return celdas


def subdividir(celda: Zona) -> list[Zona]:
    """Parte una celda en 4. Se usa cuando una celda devuelve el tope de resultados.

    Que una celda venga saturada significa que hay más negocios de los que la API
    quiso devolver, así que hay que mirarla más de cerca.
    """
    lat_medio = (celda.lat_min + celda.lat_max) / 2
    lon_medio = (celda.lon_min + celda.lon_max) / 2
    return [
        Zona(f"{celda.nombre}.{i}", lat_min, lon_min, lat_max, lon_max)
        for i, (lat_min, lon_min, lat_max, lon_max) in enumerate(
            [
                (celda.lat_min, celda.lon_min, lat_medio, lon_medio),
                (celda.lat_min, lon_medio, lat_medio, celda.lon_max),
                (lat_medio, celda.lon_min, celda.lat_max, lon_medio),
                (lat_medio, lon_medio, celda.lat_max, celda.lon_max),
            ]
        )
    ]
