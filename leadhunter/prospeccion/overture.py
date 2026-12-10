"""Proveedor Overture Maps. Gratis, sin API key, sin tarjeta y con teléfonos.

Overture es una fundación de datos abiertos (Meta, Microsoft, Amazon, TomTom) que
publica un dataset de 64 millones de lugares, agregando Foursquare, Meta,
Microsoft, AllThePlaces y otros. Se consulta como archivos Parquet en S3: no hay
API, no hay key, no hay cuota y no hay límite de retención de datos.

Contra OpenStreetMap, medido sobre los mismos gimnasios de La Plata:

    OSM       :  51 negocios,   3 con teléfono  (6%)
    Overture  : 258 negocios, 218 con teléfono (84%)

La diferencia es que OSM depende de que un voluntario cargue el teléfono a mano,
mientras que Overture agrega fuentes donde el dato lo puso el propio comercio.

DuckDB baja sólo los bloques del Parquet que hacen falta usando las estadísticas
de `bbox`, así que una consulta a una ciudad entera tarda segundos y transfiere
pocos megas, no los 64 millones de filas.
"""

import asyncio
import functools
import re
from datetime import UTC, datetime

import duckdb
import httpx

from ..logging_setup import get_logger
from .base import NegocioCrudo, Proveedor, Zona
from .clasificador import clausula_sql_excluir
from .rubros import Rubro
from .urls import clasificar_url

log = get_logger(__name__)

BUCKET = "overturemaps-us-west-2"
LISTADO_S3 = f"https://{BUCKET}.s3.us-west-2.amazonaws.com/?list-type=2&prefix=release/&delimiter=/"

# Overture puntúa cada lugar. Medido sobre la release 2026-08-19.0, bbox de La
# Plata, 14.266 lugares: con 0,2 pasaba el 93,6% —o sea, no filtraba nada— y con
# 0,6 pasa el 50,6%. La distribución de `confidence` no tiene corte bimodal
# (mediana 0,604), así que no existe un valor "correcto": el umbral es una
# decisión de cuánto volumen sacrificar. Con 334 días de cola acumulada,
# sacrificar volumen no es un costo, es el objetivo.
CONFIANZA_MINIMA = 0.6


@functools.lru_cache(maxsize=1)
def ultimo_release() -> str:
    """Descubre la release más nueva. Salen mensualmente."""
    try:
        r = httpx.get(LISTADO_S3, timeout=30)
        r.raise_for_status()
        versiones = sorted(set(re.findall(r"release/(\d{4}-\d{2}-\d{2}\.\d+)", r.text)))
        if versiones:
            log.info("Overture release: %s", versiones[-1])
            return versiones[-1]
    except Exception as e:  # noqa: BLE001 - se cae a una release conocida
        log.warning("No se pudo listar releases de Overture (%s), uso una fija", e)
    return "2026-07-22.0"


class ProveedorOverture(Proveedor):
    nombre = "overture"
    necesita_grilla = False  # una query cubre la ciudad entera

    def __init__(self, release: str | None = None) -> None:
        self._release = release or ultimo_release()
        self._con: duckdb.DuckDBPyConnection | None = None

    def _conexion(self) -> duckdb.DuckDBPyConnection:
        if self._con is None:
            self._con = duckdb.connect()
            self._con.execute("INSTALL httpfs; LOAD httpfs; SET s3_region='us-west-2';")
            # La barra de progreso de DuckDB escribe miles de líneas de escape
            # ANSI y hace ilegible el log del servicio corriendo en segundo plano.
            self._con.execute("SET enable_progress_bar=false;")
        return self._con

    async def cerrar(self) -> None:
        if self._con is not None:
            self._con.close()
            self._con = None

    @property
    def _ruta(self) -> str:
        return f"s3://{BUCKET}/release/{self._release}/theme=places/type=place/*"

    def _consulta(self, rubro: Rubro | None, zona: Zona) -> str:
        """La consulta a Overture. Sin `rubro` barre la zona entera.

        El barrido es el modo normal: bajarse el pedazo de mapa cuesta lo mismo
        con filtro que sin él (medido: 223 gimnasios en 9s la primera vez, los
        12.744 lugares de La Plata en 0,9s después), así que filtrar por rubro
        significaba bajarse la misma ciudad una vez por rubro.
        """
        if rubro is not None:
            # LIKE y no igualdad: la taxonomía tiene variantes ('coffee_shop',
            # 'cafe', 'cafeteria') y conviene atrapar las tres.
            filtro = " OR ".join(
                f"lower(categories.primary) LIKE '%{c}%'" for c in rubro.cats_overture
            )
            filtro_cat = f"({filtro})"
        else:
            # Lista negra en vez de lista blanca: se descarta lo que nunca es
            # cliente (escuelas, hospitales, estado) directamente en la consulta,
            # así ni se baja ni se guarda. Son ~8.000 de los 12.744 de La Plata.
            filtro_cat = clausula_sql_excluir()

        return f"""
        SELECT
            id,
            names.primary                       AS nombre,
            addresses[1].freeform               AS direccion,
            (bbox.xmin + bbox.xmax) / 2         AS lon,
            (bbox.ymin + bbox.ymax) / 2         AS lat,
            phones,
            emails,
            websites,
            socials,
            categories.primary                  AS categoria,
            confidence,
            -- La fecha de la fuente REAL más reciente.
            --
            -- `sources` es una lista de structs y siempre trae dos entradas,
            -- pero la segunda es un artefacto sintético de Overture
            -- (dataset='Overture', resource='confidence_calculation') que
            -- documenta cómo se calculó `confidence`: no es una fuente y hay que
            -- sacarla. Sin el filtro, la "fecha de actualización" de todos los
            -- lugares sería la de la release y la señal de fuente vieja no
            -- encontraría a nadie.
            --
            -- Medido: el 100% de los lugares tiene exactamente UNA fuente real
            -- (97,5% Meta), así que el list_max es sobre un elemento casi
            -- siempre. Se deja igual porque el esquema permite más de una.
            list_max(
                list_transform(
                    list_filter(sources, s -> s.dataset != 'Overture'),
                    s -> s.update_time
                )
            )                                   AS fuente_actualizada
        FROM read_parquet('{self._ruta}')
        WHERE bbox.xmin BETWEEN {zona.lon_min} AND {zona.lon_max}
          AND bbox.ymin BETWEEN {zona.lat_min} AND {zona.lat_max}
          AND {filtro_cat}
          AND names.primary IS NOT NULL
          AND confidence >= {CONFIANZA_MINIMA}
        -- Acá había un filtro por `operating_status != 'closed'`. La columna
        -- existe en el esquema de Overture, pero en Argentina viene NULL: 14.266
        -- de 14.266 filas, sin una sola excepción. Era un no-op que daba falsa
        -- sensación de protección contra comercios cerrados. Overture no sabe si
        -- el negocio sigue abierto; eso se valida afuera. No lo vuelvas a agregar.
        """

    async def buscar(self, rubro: Rubro | None, zona: Zona) -> list[NegocioCrudo]:
        consulta = self._consulta(rubro, zona)
        # DuckDB es síncrono y la consulta tarda segundos: va a un hilo para no
        # bloquear el event loop (el mismo que atiende el panel).
        filas = await asyncio.to_thread(lambda: self._conexion().execute(consulta).fetchall())

        negocios = [n for n in (self._parsear(f) for f in filas) if n is not None]
        que = rubro.etiqueta.lower() if rubro else "lugares (barrido completo)"
        log.info("Overture: %d %s en %s", len(negocios), que, zona.nombre)
        return negocios

    async def barrer(self, zona: Zona) -> list[NegocioCrudo]:
        """Todos los negocios vendibles de la zona, sin filtrar por rubro."""
        return await self.buscar(None, zona)

    def _parsear(self, fila: tuple) -> NegocioCrudo | None:
        (
            place_id,
            nombre,
            direccion,
            lon,
            lat,
            telefonos,
            correos,
            webs,
            redes_crudas,
            categoria,
            confianza,
            fuente_actualizada,
        ) = fila
        if not nombre:
            return None

        # Los teléfonos vienen en E.164 pero a veces con formato flojo; la
        # normalización de verdad la hace la Fase 3 con libphonenumber.
        telefono = telefonos[0] if telefonos else None
        email = correos[0] if correos else None

        sitio_web = None
        redes: dict[str, str] = {}

        for url in list(webs or []) + list(redes_crudas or []):
            tipo, limpia = clasificar_url(url)
            if tipo == "web" and sitio_web is None:
                sitio_web = limpia
            elif tipo and tipo != "web":
                redes.setdefault(tipo, limpia)

        return NegocioCrudo(
            place_id=place_id,
            nombre=nombre,
            lat=lat,
            lon=lon,
            direccion=direccion,
            telefono=telefono,
            email=email,
            sitio_web=sitio_web,
            redes=redes,
            categoria=categoria,
            confianza=confianza,
            fuente_actualizada_en=_a_fecha(fuente_actualizada),
        )


def _a_fecha(valor) -> datetime | None:
    """El `update_time` de Overture, en un datetime con zona.

    DuckDB lo devuelve como TIMESTAMP o como el texto ISO-8601 crudo según cómo
    esté tipada la columna en la release; el `list_max` de arriba funciona en los
    dos casos porque ISO-8601 ordena igual lexicográfica que cronológicamente.
    Acá se normalizan las dos formas a UTC, que es como lo guarda el modelo.
    """
    if valor is None:
        return None
    if isinstance(valor, datetime):
        fecha = valor
    else:
        try:
            fecha = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
        except ValueError:
            log.debug("Fecha de fuente ilegible en Overture: %r", valor)
            return None
    return fecha if fecha.tzinfo else fecha.replace(tzinfo=UTC)
