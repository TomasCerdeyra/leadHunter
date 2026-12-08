"""Proveedor Overpass / OpenStreetMap. Gratis, sin tarjeta, sin límite de 60.

Ventajas sobre Google: no cuesta nada, no pide billing y los datos son ODbL, así
que se pueden guardar indefinidamente (Google obliga a purgar a los 30 días).

Desventaja real: en Argentina la cobertura de comercios con teléfono cargado es
bastante más pobre que la de Google. Sirve para arrancar y para rubros bien
mapeados, no para exprimir una ciudad entera.
"""

import asyncio

import httpx

from ..logging_setup import get_logger
from .base import NegocioCrudo, Proveedor, Zona
from .rubros import Rubro
from .urls import clasificar_url

log = get_logger(__name__)

ESPEJOS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]

# Etiquetas OSM de las que puede salir cada dato. Se toma la primera que exista.
CLAVES_TELEFONO = ("contact:phone", "phone", "contact:mobile", "contact:whatsapp")
CLAVES_WEB = ("contact:website", "website", "url", "contact:url")
CLAVES_REDES = {
    "instagram": ("contact:instagram", "instagram"),
    "facebook": ("contact:facebook", "facebook"),
}


class ProveedorOverpass(Proveedor):
    nombre = "overpass"
    necesita_grilla = False  # una sola query cubre la ciudad entera

    def __init__(self, timeout: float = 120.0) -> None:
        self._timeout = timeout

    def _construir_query(self, rubro: Rubro, zona: Zona) -> str:
        bbox = zona.bbox_overpass
        filtros = "\n  ".join(
            f'nwr["{llave}"="{valor}"]({bbox});' for llave, valor in rubro.tags_osm
        )
        # 'out center tags' devuelve el centroide de ways/relations, no sólo nodos.
        return f"[out:json][timeout:90];\n(\n  {filtros}\n);\nout center tags;"

    async def buscar(self, rubro: Rubro, zona: Zona) -> list[NegocioCrudo]:
        query = self._construir_query(rubro, zona)
        datos = await self._consultar(query)
        negocios = [
            n for n in (self._parsear(e) for e in datos.get("elements", [])) if n is not None
        ]
        log.info("Overpass: %d %s en %s", len(negocios), rubro.etiqueta.lower(), zona.nombre)
        return negocios

    async def _consultar(self, query: str) -> dict:
        """Recorre los espejos hasta que alguno conteste. Overpass se satura seguido."""
        ultimo_error: Exception | None = None
        # Sin User-Agent identificable, overpass-api.de contesta 406.
        cabeceras = {"User-Agent": "LeadHunter/0.1 (prospeccion local)"}
        async with httpx.AsyncClient(timeout=self._timeout, headers=cabeceras) as cliente:
            for espejo in ESPEJOS:
                for intento in range(2):
                    try:
                        r = await cliente.post(espejo, data={"data": query})
                        if r.status_code in (429, 504):
                            espera = 5 * (intento + 1)
                            log.warning(
                                "Overpass %s saturado (%s), esperando %ds",
                                espejo.split("/")[2],
                                r.status_code,
                                espera,
                            )
                            await asyncio.sleep(espera)
                            continue
                        r.raise_for_status()
                        return r.json()
                    except Exception as e:  # noqa: BLE001 - se prueba el próximo espejo
                        ultimo_error = e
                        log.warning("Overpass %s falló: %s", espejo.split("/")[2], e)
                        break
        raise RuntimeError(f"Todos los espejos de Overpass fallaron: {ultimo_error}")

    def _parsear(self, elemento: dict) -> NegocioCrudo | None:
        tags = elemento.get("tags", {})
        nombre = tags.get("name")
        if not nombre:
            return None  # un local sin nombre no se puede prospectar

        centro = elemento.get("center", {})
        lat = elemento.get("lat", centro.get("lat"))
        lon = elemento.get("lon", centro.get("lon"))

        telefono = next((tags[k] for k in CLAVES_TELEFONO if tags.get(k)), None)
        web_cruda = next((tags[k] for k in CLAVES_WEB if tags.get(k)), None)

        redes: dict[str, str] = {}
        for red, claves in CLAVES_REDES.items():
            valor = next((tags[k] for k in claves if tags.get(k)), None)
            if valor:
                redes[red] = valor

        # Si lo que OSM llama "website" es en realidad un Instagram, va a redes.
        # Ese negocio es SIN_WEB comercialmente, y de los mejores leads que hay.
        sitio_web = None
        if web_cruda:
            tipo, url = clasificar_url(web_cruda)
            if tipo == "web":
                sitio_web = url
            elif tipo:
                redes.setdefault(tipo, url)

        return NegocioCrudo(
            place_id=f"{elemento['type']}/{elemento['id']}",
            nombre=nombre,
            lat=lat,
            lon=lon,
            direccion=self._armar_direccion(tags),
            telefono=telefono,
            sitio_web=sitio_web,
            redes=redes,
        )

    @staticmethod
    def _armar_direccion(tags: dict) -> str | None:
        partes = [
            " ".join(p for p in (tags.get("addr:street"), tags.get("addr:housenumber")) if p),
            tags.get("addr:city"),
        ]
        direccion = ", ".join(p for p in partes if p)
        return direccion or None
