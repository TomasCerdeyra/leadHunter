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

import httpx

from ..logging_setup import get_logger
from .base import Zona

log = get_logger(__name__)

NOMINATIM = "https://nominatim.openstreetmap.org/search"

# La política de uso de Nominatim pide User-Agent identificable y 1 request/seg.
USER_AGENT = "LeadHunter/0.1 (prospeccion local; contacto via github)"
_candado_nominatim = asyncio.Lock()

METROS_POR_GRADO_LAT = 111_320.0


def _metros_por_grado_lon(lat: float) -> float:
    return METROS_POR_GRADO_LAT * math.cos(math.radians(lat))


async def geocodificar(ciudad: str, pais: str = "AR") -> Zona:
    """Convierte 'La Plata' en una caja delimitadora usando Nominatim (gratis)."""
    async with _candado_nominatim:
        async with httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT}) as cliente:
            r = await cliente.get(
                NOMINATIM,
                params={
                    "q": ciudad,
                    "countrycodes": pais.lower(),
                    "format": "jsonv2",
                    "limit": 1,
                },
            )
            r.raise_for_status()
            datos = r.json()
        await asyncio.sleep(1.0)  # respetar el rate limit

    if not datos:
        raise ValueError(f"No se encontró la ciudad {ciudad!r} en {pais}")

    d = datos[0]
    # Nominatim devuelve boundingbox como [sur, norte, oeste, este] en strings.
    sur, norte, oeste, este = (float(x) for x in d["boundingbox"])
    zona = Zona(
        nombre=ciudad,
        lat_min=sur,
        lon_min=oeste,
        lat_max=norte,
        lon_max=este,
    )
    log.info("Geocodificado %r -> %s (%s)", ciudad, zona, d.get("display_name", "")[:60])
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
