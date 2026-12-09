"""Contrato común de los proveedores de prospectos.

La idea de tener una interfaz y no llamar a Google directo: Overpass es gratis
pero tiene menos cobertura, Google tiene mucha más pero necesita tarjeta. Podés
arrancar con uno y cambiar al otro sin tocar el resto del pipeline.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from ..models import Vitalidad

if TYPE_CHECKING:
    from .rubros import Rubro


@dataclass(frozen=True)
class Zona:
    """Un área geográfica donde buscar, con su caja delimitadora."""

    nombre: str
    lat_min: float
    lon_min: float
    lat_max: float
    lon_max: float
    # ISO code of the country the zone is in ("AR"); empty when unknown.
    pais: str = ""

    @property
    def centro(self) -> tuple[float, float]:
        return ((self.lat_min + self.lat_max) / 2, (self.lon_min + self.lon_max) / 2)

    @property
    def bbox_overpass(self) -> str:
        """Overpass QL quiere (sur,oeste,norte,este)."""
        return f"{self.lat_min},{self.lon_min},{self.lat_max},{self.lon_max}"

    def __repr__(self) -> str:
        return f"<Zona {self.nombre} [{self.lat_min:.3f},{self.lon_min:.3f} .. {self.lat_max:.3f},{self.lon_max:.3f}]>"


@dataclass
class NegocioCrudo:
    """Un negocio tal como lo devolvió el proveedor, antes de auditarlo."""

    place_id: str
    nombre: str
    lat: float | None = None
    lon: float | None = None
    direccion: str | None = None
    telefono: str | None = None
    email: str | None = None
    sitio_web: str | None = None
    # La categoría cruda del proveedor. Con el barrido por zona es lo que
    # decide el rubro, así que viaja desde la consulta hasta el lead.
    categoria: str | None = None
    # Clave del rubro cuando el proveedor ya lo sabe. Google busca rubro por
    # rubro, así que cada resultado trae el rubro de la consulta que lo encontró
    # y no hace falta adivinarlo por la categoría.
    rubro: str | None = None
    # Lo que el proveedor sabe de si el negocio sigue abierto. Sólo Google lo
    # informa (`businessStatus`); los demás lo dejan en None.
    vitalidad: Vitalidad | None = None

    # Redes sociales que el proveedor ya nos dio. Si hay redes pero no sitio web,
    # es un SOLO_REDES cantado y nos ahorramos una request en la auditoría.
    redes: dict[str, str] = field(default_factory=dict)

    # --- Señales de calidad de ficha (por ahora sólo las publica Overture) ---
    # Overpass y Google no tienen nada equivalente y las dejan en None; el
    # puntaje de `leadhunter/puntaje.py` lo tolera a propósito.
    confianza: float | None = None
    fuente_actualizada_en: datetime | None = None

    # --- Ficha completa de Google (sólo Google; los demás la dejan en None) ---
    # `ficha` es {columna de Lead: valor} para cada columna de
    # `models.COLUMNAS_FICHA_GOOGLE`, respuesta cruda incluida; `resenas` es una
    # lista de {columna de Resena: valor}.
    ficha: dict | None = None
    resenas: list[dict] | None = None

    @property
    def tiene_algo_de_contacto(self) -> bool:
        return bool(self.telefono or self.email or self.sitio_web or self.redes)


# Google's `priceLevels` values the owner can filter by, with their label.
# PRICE_LEVEL_FREE / UNSPECIFIED are not accepted by Text Search as a filter.
NIVELES_PRECIO: dict[str, str] = {
    "PRICE_LEVEL_INEXPENSIVE": "Económico",
    "PRICE_LEVEL_MODERATE": "Moderado",
    "PRICE_LEVEL_EXPENSIVE": "Caro",
    "PRICE_LEVEL_VERY_EXPENSIVE": "Muy caro",
}


@dataclass(frozen=True)
class ParametrosBusqueda:
    """Optional Text Search filters chosen for one sweep (S4).

    The defaults send nothing: a sweep without parameters asks exactly what it
    always asked. Validated by `prospeccion.barrido.normalizar_parametros`.
    """

    incluir_sin_local: bool = False
    calificacion_minima: float | None = None
    niveles_precio: tuple[str, ...] = ()
    abierto_ahora: bool = False
    # Only places whose types include the rubro's includedType. Off by default:
    # small-town businesses are often filed under a generic type ("store").
    tipo_estricto: bool = False

    def cuerpo(self) -> dict:
        """The keys to add to a Text Search body; only the chosen ones."""
        cuerpo: dict = {}
        if self.incluir_sin_local:
            cuerpo["includePureServiceAreaBusinesses"] = True
        if self.calificacion_minima is not None:
            cuerpo["minRating"] = self.calificacion_minima
        if self.niveles_precio:
            cuerpo["priceLevels"] = list(self.niveles_precio)
        if self.abierto_ahora:
            cuerpo["openNow"] = True
        if self.tipo_estricto:
            cuerpo["strictTypeFiltering"] = True
        return cuerpo


class Proveedor(ABC):
    """Fuente de prospectos."""

    nombre: str

    # Overpass devuelve todo lo que hay en una bbox de una sola query.
    # Google corta en 60 resultados por búsqueda, así que hay que grillar.
    necesita_grilla: bool = False

    # Sweeping a city in pieces. Only Google uses it: one sweep costs rubros x
    # cells requests and the owner decides how many to spend each time. Before
    # `buscar`, the engine sets `rubros_a_barrer` (None = whole catalog) and
    # `progreso` ({"completos": [...], "en_curso": {rubro: next_cell}}) and,
    # optionally, `informar` (a callback for live status). After it, the
    # provider leaves `rubros_terminados`, `avance_pendiente` (the unfinished
    # {"rubro", "celda", "celdas"} pair, or None), `celdas_total` and `corte`
    # (why it stopped early, or None). The other providers ignore all of this
    # and always finish.
    puede_retomar: bool = False
    rubros_a_barrer: list[str] | None = None
    progreso: dict | None = None
    informar: Callable[[str], None] | None = None
    rubros_terminados: list[str] = []
    avance_pendiente: dict | None = None
    celdas_total: int | None = None
    corte: str | None = None
    requests_hechas: int = 0
    # Search filters for this run (only Google reads them); None = no filter.
    parametros: ParametrosBusqueda | None = None

    @abstractmethod
    async def buscar(self, rubro: "Rubro", zona: Zona) -> list[NegocioCrudo]:
        """Devuelve los negocios del rubro dentro de la zona, ya deduplicados."""

    async def cerrar(self) -> None:  # noqa: B027 - optional hook, a no-op by default
        """Libera recursos (clientes HTTP, etc)."""
