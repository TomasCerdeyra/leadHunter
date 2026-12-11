"""Proveedor Google Places API (New).

Dos cosas que definen el diseño de este archivo:

1. **El field mask decide el precio.** Se paga el SKU del campo más caro que
   se pida. `websiteUri` e `internationalPhoneNumber` ya caen en Enterprise,
   así que no hay forma de esquivarlo; y como subir a Enterprise + Atmosphere
   tiene el mismo free tier (1.000 requests/mes gratis), se pide toda la ficha
   que sirve para conocer el negocio (calificación, reseñas, horarios, precios,
   si atiende sin local, servicios...) y se guarda aunque hoy no se use. El
   tope mensual de 900 (`google_cuota_mensual`) no cambia.

2. **Una búsqueda devuelve 60 resultados y se acabó.** No importa que haya 3.000
   gimnasios en la ciudad. Por eso se grilla la zona y se subdividen las celdas
   que vuelven llenas: una celda saturada significa que quedaron negocios afuera.

3. **Barrer la ciudad es recorrer el catálogo.** Google no tiene un "dame todo
   lo que hay en esta caja": cada búsqueda es por texto y tipo. Sin rubro,
   `buscar` pregunta rubro por rubro del catálogo de `rubros.py` y cada
   resultado sale etiquetado con el rubro de la consulta que lo encontró.

Cada request se cuenta contra una cuota diaria y una mensual en la base. Es el
cortafuegos contra la factura sorpresa.
"""

import asyncio
import math
from datetime import UTC, date, datetime, timedelta

import httpx

from ..config import get_config
from ..cuota import ControlDeCuota, CuotaAgotada, topes_google
from ..logging_setup import get_logger
from ..models import DIAS_ACTIVO, Vitalidad
from ..pais import pais_de_busqueda
from . import en_vivo
from . import rubros as catalogo
from .base import NegocioCrudo, Proveedor, Zona
from .clasificador import rubro_de_tipo_google
from .geo import METROS_POR_GRADO_LAT, dividir_en_celdas, subdividir
from .rubros import Rubro
from .urls import clasificar_url

log = get_logger(__name__)

ENDPOINT = "https://places.googleapis.com/v1/places:searchText"
# Zone sweep (see docs/barrido-google.md): Nearby Search, 20 places at most, no pages.
ENDPOINT_CERCANOS = "https://places.googleapis.com/v1/places:searchNearby"
TOPE_CERCANOS = 20
# Below this side a saturated cell is accepted as is instead of split again.
LADO_MINIMO_ZONA_M = 100.0

# Primary types that are never a client, excluded in the request itself so they
# do not take any of the 20 places a request returns (Google allows 50). Measured
# in the center of San Pedro: lodging alone was 150 of 905 places. Everything
# else comes in, even what Google files as plain `store` or `service`: that is
# where most owner-operated businesses are. Valid types: `tipos_google.TABLA_A`.
TIPOS_EXCLUIDOS_ZONA: tuple[str, ...] = (
    # Lodging and housing
    "lodging",
    "hotel",
    "motel",
    "hostel",
    "bed_and_breakfast",
    "guest_house",
    "campground",
    "apartment_building",
    "apartment_complex",
    "housing_complex",
    # Education
    "school",
    "primary_school",
    "secondary_school",
    "preschool",
    "university",
    "educational_institution",
    # Worship
    "church",
    "mosque",
    "synagogue",
    # Health institutions
    "hospital",
    "general_hospital",
    # Banks and fuel
    "bank",
    "atm",
    "gas_station",
    # Government and public services
    "government_office",
    "local_government_office",
    "city_hall",
    "courthouse",
    "police",
    "fire_station",
    "post_office",
    "library",
    # Transport
    "bus_stop",
    "bus_station",
    "train_station",
    "transit_station",
    "parking",
    # Public spaces and sights
    "park",
    "playground",
    "plaza",
    "cemetery",
    "stadium",
    "museum",
    "historical_landmark",
    "tourist_attraction",
    # Companies and organizations that do not hire a freelancer
    "manufacturer",
    "corporate_office",
    "association_or_organization",
    "non_profit_organization",
)

# Every useful field of the Pro, Enterprise and Enterprise + Atmosphere tiers of
# Text Search (New). Left out on purpose: icons, EV/fuel, transit and sub-place
# fields, and searchUri — nothing a prospect database uses.
_CAMPOS_PLACE = (
    # Essentials / Pro
    "id",
    "accessibilityOptions",
    "addressComponents",
    "adrFormatAddress",
    "businessStatus",
    "displayName",
    "formattedAddress",
    "googleMapsLinks",
    "googleMapsUri",
    "location",
    "openingDate",
    "photos",
    "plusCode",
    "postalAddress",
    "primaryType",
    "primaryTypeDisplayName",
    "pureServiceAreaBusiness",
    "shortFormattedAddress",
    "timeZone",
    "types",
    "utcOffsetMinutes",
    "viewport",
    # Enterprise
    "currentOpeningHours",
    "internationalPhoneNumber",
    "nationalPhoneNumber",
    "priceLevel",
    "priceRange",
    "rating",
    "regularOpeningHours",
    "userRatingCount",
    "websiteUri",
    # Enterprise + Atmosphere
    "allowsDogs",
    "curbsidePickup",
    "delivery",
    "dineIn",
    "editorialSummary",
    "generativeSummary",
    "goodForChildren",
    "goodForGroups",
    "goodForWatchingSports",
    "liveMusic",
    "menuForChildren",
    "outdoorSeating",
    "parkingOptions",
    "paymentOptions",
    "reservable",
    "restroom",
    "reviews",
    "reviewSummary",
    "servesBeer",
    "servesBreakfast",
    "servesBrunch",
    "servesCocktails",
    "servesCoffee",
    "servesDessert",
    "servesDinner",
    "servesLunch",
    "servesVegetarianFood",
    "servesWine",
    "takeout",
)
CAMPOS = ",".join([*(f"places.{c}" for c in _CAMPOS_PLACE), "nextPageToken"])


def _ruta(*claves: str):
    """Reads a nested value of the place, or None if any step is missing."""

    def leer(place: dict):
        valor = place
        for clave in claves:
            if not isinstance(valor, dict):
                return None
            valor = valor.get(clave)
        return valor

    return leer


def _booleano(*claves: str):
    leer = _ruta(*claves)
    return lambda place: v if isinstance(v := leer(place), bool) else None


def _texto(*claves: str):
    leer = _ruta(*claves)
    return lambda place: v if isinstance(v := leer(place), str) and v else None


def _numero(*claves: str):
    leer = _ruta(*claves)
    return lambda place: v if isinstance(v := leer(place), (int, float)) else None


def _dinero(clave: str):
    """`priceRange.startPrice` / `endPrice` (Money: units string + nanos) as a float."""

    def leer(place: dict) -> float | None:
        dinero = _ruta("priceRange", clave)(place)
        if not isinstance(dinero, dict) or "units" not in dinero:
            return None
        try:
            return int(dinero["units"]) + dinero.get("nanos", 0) / 1e9
        except (TypeError, ValueError):
            return None

    return leer


def _moneda(place: dict) -> str | None:
    rango = place.get("priceRange") or {}
    for extremo in ("startPrice", "endPrice"):
        if moneda := (rango.get(extremo) or {}).get("currencyCode"):
            return moneda
    return None


def _fecha_apertura(place: dict) -> date | None:
    """`openingDate` only when it is a full date; partial ones stay in the raw backup."""
    f = place.get("openingDate") or {}
    try:
        return date(f["year"], f["month"], f["day"])
    except (KeyError, TypeError, ValueError):
        return None


def _tipos(place: dict) -> list[str] | None:
    tipos = place.get("types")
    return list(tipos) if isinstance(tipos, list) and tipos else None


def _cantidad_fotos(place: dict) -> int | None:
    fotos = place.get("photos")
    return len(fotos) if isinstance(fotos, list) else None


def _horarios(place: dict) -> dict | None:
    horarios = {
        clave: place[campo]
        for clave, campo in (
            ("regulares", "regularOpeningHours"),
            ("actuales", "currentOpeningHours"),
        )
        if place.get(campo)
    }
    return horarios or None


# Lead column -> how to read it from the place. One entry per column of
# `models.COLUMNAS_FICHA_GOOGLE` (a test keeps them in sync).
FICHA = {
    "direccion_corta": _texto("shortFormattedAddress"),
    "codigo_postal": _texto("postalAddress", "postalCode"),
    "localidad": _texto("postalAddress", "locality"),
    "provincia": _texto("postalAddress", "administrativeArea"),
    "plus_code": _texto("plusCode", "globalCode"),
    "estado_negocio": _texto("businessStatus"),
    "tipo_principal": _texto("primaryType"),
    "tipo_principal_nombre": _texto("primaryTypeDisplayName", "text"),
    "tipos": _tipos,
    "sin_local": _booleano("pureServiceAreaBusiness"),
    "fecha_apertura": _fecha_apertura,
    "zona_horaria": _texto("timeZone", "id"),
    "google_maps_uri": _texto("googleMapsUri"),
    "cantidad_fotos": _cantidad_fotos,
    "acceso_silla_entrada": _booleano("accessibilityOptions", "wheelchairAccessibleEntrance"),
    "acceso_silla_estacionamiento": _booleano(
        "accessibilityOptions", "wheelchairAccessibleParking"
    ),
    "acceso_silla_banio": _booleano("accessibilityOptions", "wheelchairAccessibleRestroom"),
    "acceso_silla_asientos": _booleano("accessibilityOptions", "wheelchairAccessibleSeating"),
    "telefono_nacional": _texto("nationalPhoneNumber"),
    "calificacion": _numero("rating"),
    "cantidad_resenas": _numero("userRatingCount"),
    "nivel_precio": _texto("priceLevel"),
    "precio_desde": _dinero("startPrice"),
    "precio_hasta": _dinero("endPrice"),
    "precio_moneda": _moneda,
    "horarios": _horarios,
    "resumen_editorial": _texto("editorialSummary", "text"),
    "resumen_generativo": _texto("generativeSummary", "overview", "text"),
    "resumen_resenas": _texto("reviewSummary", "text", "text"),
    "admite_perros": _booleano("allowsDogs"),
    "retiro_en_vereda": _booleano("curbsidePickup"),
    "delivery": _booleano("delivery"),
    "consumo_en_local": _booleano("dineIn"),
    "apto_ninos": _booleano("goodForChildren"),
    "apto_grupos": _booleano("goodForGroups"),
    "musica_en_vivo": _booleano("liveMusic"),
    "mesas_afuera": _booleano("outdoorSeating"),
    "acepta_reservas": _booleano("reservable"),
    "tiene_banio": _booleano("restroom"),
    "para_llevar": _booleano("takeout"),
    "sirve_desayuno": _booleano("servesBreakfast"),
    "sirve_almuerzo": _booleano("servesLunch"),
    "sirve_cena": _booleano("servesDinner"),
    "sirve_brunch": _booleano("servesBrunch"),
    "sirve_cafe": _booleano("servesCoffee"),
    "sirve_postres": _booleano("servesDessert"),
    "sirve_cerveza": _booleano("servesBeer"),
    "sirve_vino": _booleano("servesWine"),
    "sirve_cocteles": _booleano("servesCocktails"),
    "sirve_vegetariano": _booleano("servesVegetarianFood"),
    "menu_infantil": _booleano("menuForChildren"),
    "para_ver_deportes": _booleano("goodForWatchingSports"),
    "acepta_tarjeta_credito": _booleano("paymentOptions", "acceptsCreditCards"),
    "acepta_tarjeta_debito": _booleano("paymentOptions", "acceptsDebitCards"),
    "solo_efectivo": _booleano("paymentOptions", "acceptsCashOnly"),
    "acepta_pago_nfc": _booleano("paymentOptions", "acceptsNfc"),
    "estacionamiento_gratis": _booleano("parkingOptions", "freeParkingLot"),
    "estacionamiento_pago": _booleano("parkingOptions", "paidParkingLot"),
    "estacionamiento_calle_gratis": _booleano("parkingOptions", "freeStreetParking"),
    "estacionamiento_calle_pago": _booleano("parkingOptions", "paidStreetParking"),
    "estacionamiento_valet": _booleano("parkingOptions", "valetParking"),
    "cochera_gratis": _booleano("parkingOptions", "freeGarageParking"),
    "cochera_paga": _booleano("parkingOptions", "paidGarageParking"),
    "datos_google": lambda place: place,
}


def _fecha_hora(texto: str | None) -> datetime | None:
    """RFC 3339 `publishTime` (Google sends up to nanoseconds)."""
    if not texto:
        return None
    limpio = texto.replace("Z", "+00:00")
    if "." in limpio:
        # fromisoformat takes at most microseconds: trim the fraction.
        entero, resto = limpio.split(".", 1)
        fraccion = "".join(ch for ch in resto if ch.isdigit())
        zona = resto[len(fraccion) :]
        limpio = f"{entero}.{fraccion[:6].ljust(6, '0')}{zona}"
    try:
        return datetime.fromisoformat(limpio)
    except ValueError:
        return None


def _resenas(place: dict) -> list[dict]:
    """One dict per review, keyed by `Resena` column."""
    resenas = []
    for r in place.get("reviews") or []:
        if not isinstance(r, dict):
            continue
        resenas.append(
            {
                "autor": _texto("authorAttribution", "displayName")(r),
                "calificacion": _numero("rating")(r),
                "texto": _texto("text", "text")(r),
                "texto_original": _texto("originalText", "text")(r),
                "idioma_original": _texto("originalText", "languageCode")(r),
                "publicada_en": _fecha_hora(r.get("publishTime")),
                "hace_cuanto": _texto("relativePublishTimeDescription")(r),
            }
        )
    return resenas


# businessStatus -> Vitalidad. CLOSED_PERMANENTLY never reaches this: it is not a lead.
VITALIDAD_POR_ESTADO = {
    "OPERATIONAL": Vitalidad.GOOGLE_ABIERTO,
    "CLOSED_TEMPORARILY": Vitalidad.GOOGLE_CERRADO,
    "CLOSED_PERMANENTLY": Vitalidad.GOOGLE_CERRADO,
}


def vitalidad_de_google(
    estado: str | None, resenas: list[dict] | None, ahora: datetime | None = None
) -> Vitalidad | None:
    """`businessStatus` plus the latest review: open with a review published
    in the last `DIAS_ACTIVO` days is GOOGLE_ACTIVO, any other open is
    GOOGLE_ABIERTO. Works on the reviews as `_resenas` returns them and as
    stored in `Resena` (a `publicada_en` datetime each).
    """
    vitalidad = VITALIDAD_POR_ESTADO.get(estado)
    if vitalidad is not Vitalidad.GOOGLE_ABIERTO:
        return vitalidad
    limite = (ahora or datetime.now(UTC)) - timedelta(days=DIAS_ACTIVO)
    for r in resenas or []:
        fecha = r.get("publicada_en")
        if fecha is None:
            continue
        if fecha.tzinfo is None:  # SQLite drops the zone
            fecha = fecha.replace(tzinfo=UTC)
        if fecha >= limite:
            return Vitalidad.GOOGLE_ACTIVO
    return vitalidad


TOPE_POR_BUSQUEDA = 60  # 3 páginas de 20; techo duro de la API
PROFUNDIDAD_MAX = 3  # hasta dónde subdividir una celda saturada

# Nearby Search has no pages, so its mask has no nextPageToken.
CAMPOS_CERCANOS = ",".join(f"places.{c}" for c in _CAMPOS_PLACE)


def _lado_m(celda: Zona) -> float:
    """The cell's shorter side, in meters."""
    lat = (celda.lat_min + celda.lat_max) / 2
    alto = (celda.lat_max - celda.lat_min) * METROS_POR_GRADO_LAT
    ancho = (celda.lon_max - celda.lon_min) * METROS_POR_GRADO_LAT * math.cos(math.radians(lat))
    return min(alto, ancho)


def _medio_diagonal_m(celda: Zona) -> float:
    """Radius of the circle that covers the whole cell."""
    lat = (celda.lat_min + celda.lat_max) / 2
    alto = (celda.lat_max - celda.lat_min) * METROS_POR_GRADO_LAT
    ancho = (celda.lon_max - celda.lon_min) * METROS_POR_GRADO_LAT * math.cos(math.radians(lat))
    return math.hypot(alto, ancho) / 2


def _como_lista(celda: Zona) -> list[float]:
    """A cell as stored and published: south, west, north, east."""
    return [celda.lat_min, celda.lon_min, celda.lat_max, celda.lon_max]


def _adentro(negocio: NegocioCrudo, celda: Zona) -> bool:
    """The circle sticks out of the cell: what is outside belongs to a neighbor."""
    if negocio.lat is None or negocio.lon is None:
        return False
    return (
        celda.lat_min <= negocio.lat <= celda.lat_max
        and celda.lon_min <= negocio.lon <= celda.lon_max
    )


def _del_centro_hacia_afuera(celdas: list[Zona], zona: Zona) -> list[Zona]:
    lat0, lon0 = zona.centro
    return sorted(celdas, key=lambda c: math.hypot(c.centro[0] - lat0, c.centro[1] - lon0))


# Se reexporta porque históricamente vivía acá: quien atrapa la excepción de una
# búsqueda de Google la busca en este módulo.
__all__ = ["ProveedorGooglePlaces", "CuotaAgotada", "CAMPOS", "ENDPOINT", "FICHA"]


class ProveedorGooglePlaces(Proveedor):
    nombre = "google"
    necesita_grilla = True
    puede_retomar = True
    # "rubros": Text Search rubro by rubro. "zona": the whole zone with Nearby
    # Search, rubro assigned from the Google type (see `_barrer_por_zona`).
    modo: str = "rubros"
    # Zone sweep only: cells still to search, as [lat_min, lon_min, lat_max,
    # lon_max]. [] = the zone is finished. Set after every zone sweep.
    zona_pendiente: list[list[float]] | None = None

    def __init__(
        self,
        api_key: str | None = None,
        lado_celda_m: float = 2000.0,
        limite_requests: int | None = None,
    ) -> None:
        c = get_config()
        self._api_key = api_key or c.google_maps_api_key
        if not self._api_key:
            raise ValueError(
                "Falta GOOGLE_MAPS_API_KEY en el .env. "
                "Se crea en console.cloud.google.com con billing habilitado."
            )
        # Cuota de *prospección*, separada de la de validación a propósito: ver
        # `leadhunter/cuota.py`. `limite_requests` es el tope de esta corrida.
        diario, mensual = topes_google()
        self._cuota = ControlDeCuota(
            self.nombre,
            diario,
            limite_corrida=limite_requests,
            variable_env="el tope por día en Configuración (⚙)",
            cuota_mensual=mensual,
            variable_env_mensual="el tope por mes en Configuración (⚙)",
        )
        self._cuota_diaria = diario
        self._pais = pais_de_busqueda()
        self._lado_celda_m = lado_celda_m
        self._cliente = httpx.AsyncClient(
            timeout=30,
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": self._api_key,
                "X-Goog-FieldMask": CAMPOS,
            },
        )

    async def cerrar(self) -> None:
        await self._cliente.aclose()

    # ---------------------------------------------------------------- cuota

    def _verificar_cuota(self) -> int:
        return self._cuota.verificar()

    def _contar_request(self) -> None:
        self._cuota.contar()

    # -------------------------------------------------------------- búsqueda

    @property
    def requests_hechas(self) -> int:
        """Requests sent by this instance (the per-run budget counts these)."""
        return self._cuota.requests_hechas

    def _plan(self, rubro: Rubro | None) -> list[Rubro]:
        """The rubros to walk, interrupted ones first, finished ones never.

        With a fixed rubro (the `prospectar` command) it is just that one. A
        city sweep walks `rubros_a_barrer` (None = the whole catalog) minus what
        `progreso` says is finished.
        """
        if rubro is not None:
            return [rubro]
        claves = self.rubros_a_barrer or list(catalogo.RUBROS)
        progreso = self.progreso or {}
        completos = set(progreso.get("completos", ()))
        en_curso = progreso.get("en_curso", {})
        pendientes = [catalogo.RUBROS[c] for c in claves if c not in completos]
        return sorted(pendientes, key=lambda r: r.clave not in en_curso)

    async def buscar(self, rubro: Rubro | None, zona: Zona) -> list[NegocioCrudo]:
        """Con rubro, busca ese. Sin rubro, barre la zona recorriendo el catálogo.

        Un negocio que aparece en dos rubros queda con el primero que lo trajo.
        Cada rubro a medias arranca en la celda que dice `progreso["en_curso"]`
        y los terminados no se consultan. Si la cuota (o el tope de la corrida)
        corta en el medio, se devuelve lo juntado hasta ahí: `rubros_terminados`
        dice qué rubros se completaron y `avance_pendiente` qué par (rubro,
        celda) quedó sin terminar.

        With `modo == "zona"` and no rubro it sweeps the whole zone instead:
        see `_barrer_por_zona`.
        """
        if zona.pais:  # the place's own country, over the PAIS setting
            self._pais = zona.pais
        if rubro is None and self.modo == "zona":
            return await self._barrer_por_zona(zona)
        celdas = dividir_en_celdas(zona, self._lado_celda_m)
        plan = self._plan(rubro)
        en_curso = (self.progreso or {}).get("en_curso", {}) if rubro is None else {}
        self.celdas_total = len(celdas)
        self.avance_pendiente = None
        self.rubros_terminados = []
        self.corte = None

        # Quota already exhausted before starting raises, as it always did.
        log.info(
            "Google: %s en %s -> %d rubros x %d celdas de %.0fm (cuota %d/%d usada hoy)",
            rubro.etiqueta.lower() if rubro else "barrido",
            zona.nombre,
            len(plan),
            len(celdas),
            self._lado_celda_m,
            self._verificar_cuota(),
            self._cuota_diaria,
        )

        encontrados: dict[str, NegocioCrudo] = {}
        try:
            for r in plan:
                for i in range(en_curso.get(r.clave, 0), len(celdas)):
                    # A pair counts as done only once it finished, subdivisions included.
                    self.avance_pendiente = {"rubro": r.clave, "celda": i, "celdas": len(celdas)}
                    if self.informar:
                        self.informar(
                            f"{r.etiqueta} · celda {i + 1}/{len(celdas)} · "
                            f"{self.requests_hechas} pedidos"
                        )
                    await self._buscar_en_celda(r, celdas[i], encontrados, profundidad=0)
                self.rubros_terminados.append(r.clave)
            self.avance_pendiente = None
        except CuotaAgotada as e:
            self.corte = str(e)
            log.warning(
                "%s Devuelvo los %d leads juntados hasta acá; se retoma en %s.",
                e,
                len(encontrados),
                self.avance_pendiente,
            )
        except httpx.HTTPError as e:
            if rubro is not None:
                raise  # a one-off search (`prospectar`, `comparar`) reports it as before
            # Keep what was found and where it stopped: a network hiccup must
            # not throw away the requests already paid for.
            self.corte = f"Google no respondió: {e}"
            log.error(
                "%s Se guarda lo juntado; se retoma en %s.", self.corte, self.avance_pendiente
            )

        log.info("Google: %d negocios únicos en %s", len(encontrados), zona.nombre)
        return list(encontrados.values())

    # ------------------------------------------------------------ zone sweep

    async def _barrer_por_zona(self, zona: Zona) -> list[NegocioCrudo]:
        """Every business of the zone, rubro taken from its Google type.

        Cells go from the center out (where most businesses are per request). A
        cell that returns the cap is split in 4 and its children are searched
        before the next cell, down to `LADO_MINIMO_ZONA_M`. `progreso
        ["zona_pendiente"]` resumes an interrupted sweep; when the budget or the
        network stops it, `zona_pendiente` keeps the cells not searched yet. A
        cell counts as searched once its request was answered.
        """
        guardadas = (self.progreso or {}).get("zona_pendiente")
        iniciales = _del_centro_hacia_afuera(dividir_en_celdas(zona, self._lado_celda_m), zona)
        if guardadas is None:
            pendientes = iniciales
        else:
            pendientes = [Zona(zona.nombre, *c) for c in guardadas]
        self.celdas_total = len(iniciales)
        self.avance_pendiente = None
        self.rubros_terminados = []
        self.corte = None
        log.info(
            "Google: barrido por zona de %s -> %d celdas por mirar (cuota %d/%d usada hoy)",
            zona.nombre,
            len(pendientes),
            self._verificar_cuota(),
            self._cuota_diaria,
        )

        caja = [zona.lat_min, zona.lon_min, zona.lat_max, zona.lon_max]
        hechas: list[list[float]] = []

        def publicar(actual: Zona | None) -> None:
            en_vivo.publicar(
                zona.nombre,
                caja,
                _como_lista(actual) if actual else None,
                hechas,
                [_como_lista(c) for c in pendientes],
            )

        encontrados: dict[str, NegocioCrudo] = {}
        try:
            while pendientes:
                celda = pendientes[0]
                publicar(celda)
                if self.informar:
                    self.informar(
                        f"Toda la zona · {len(encontrados)} negocios · "
                        f"{len(pendientes)} celdas por mirar · {self.requests_hechas} pedidos"
                    )
                lugares = await self._cercanos(celda)
                pendientes.pop(0)
                hechas.append(_como_lista(celda))
                for place in lugares:
                    negocio = self._parsear(place)
                    if negocio is None or not _adentro(negocio, celda):
                        continue
                    negocio.categoria = place.get("primaryType")
                    negocio.rubro = rubro_de_tipo_google(
                        negocio.categoria, place.get("types"), negocio.nombre
                    )
                    encontrados.setdefault(negocio.place_id, negocio)
                if len(lugares) >= TOPE_CERCANOS:
                    if _lado_m(celda) / 2 >= LADO_MINIMO_ZONA_M:
                        pendientes[0:0] = _del_centro_hacia_afuera(subdividir(celda), zona)
                    else:
                        log.info("Celda %s llena con el lado mínimo: se acepta así", celda)
        except CuotaAgotada as e:
            self.corte = str(e)
            log.warning("%s Quedan %d celdas para retomar.", e, len(pendientes))
        except httpx.HTTPError as e:
            self.corte = f"Google no respondió: {e}"
            log.error("%s Se guarda lo juntado; quedan %d celdas.", self.corte, len(pendientes))

        publicar(None)
        self.zona_pendiente = [_como_lista(c) for c in pendientes]
        log.info("Google: %d negocios únicos en %s", len(encontrados), zona.nombre)
        return list(encontrados.values())

    async def _cercanos(self, celda: Zona) -> list[dict]:
        """One Nearby Search over the circle that covers the cell (one request)."""
        lat, lon = celda.centro
        cuerpo = {
            "excludedPrimaryTypes": list(TIPOS_EXCLUIDOS_ZONA),
            "maxResultCount": TOPE_CERCANOS,
            "rankPreference": "DISTANCE",
            "languageCode": "es",
            **({"regionCode": self._pais} if self._pais else {}),
            "locationRestriction": {
                "circle": {
                    "center": {"latitude": lat, "longitude": lon},
                    "radius": _medio_diagonal_m(celda),
                }
            },
        }
        for _ in range(3):
            self._verificar_cuota()
            r = await self._cliente.post(
                ENDPOINT_CERCANOS, json=cuerpo, headers={"X-Goog-FieldMask": CAMPOS_CERCANOS}
            )
            self._contar_request()
            if r.status_code == 429:
                log.warning("Google devolvió 429, esperando 10s")
                await asyncio.sleep(10)
                continue
            if r.status_code != 200:
                log.error("Google %s: %s", r.status_code, r.text[:300])
                r.raise_for_status()
            return r.json().get("places", [])
        raise httpx.HTTPError("Google devolvió 429 tres veces seguidas")

    async def _buscar_en_celda(
        self,
        rubro: Rubro,
        celda: Zona,
        acumulador: dict[str, NegocioCrudo],
        profundidad: int,
    ) -> None:
        resultados = await self._paginar(rubro, celda)
        for negocio in resultados:
            negocio.rubro = rubro.clave
            acumulador.setdefault(negocio.place_id, negocio)

        # Celda llena = quedaron negocios sin devolver. Se mira más de cerca.
        if len(resultados) >= TOPE_POR_BUSQUEDA and profundidad < PROFUNDIDAD_MAX:
            log.debug(
                "Celda %s saturada (%d resultados), subdividiendo (nivel %d)",
                celda.nombre,
                len(resultados),
                profundidad + 1,
            )
            for sub in subdividir(celda):
                await self._buscar_en_celda(rubro, sub, acumulador, profundidad + 1)

    async def _paginar(self, rubro: Rubro, celda: Zona) -> list[NegocioCrudo]:
        """Hasta 3 páginas de 20. Cada página es un request facturado aparte."""
        negocios: list[NegocioCrudo] = []
        token: str | None = None
        filtros = self.parametros.cuerpo() if self.parametros else {}

        for _ in range(3):
            self._verificar_cuota()

            cuerpo: dict = {
                "textQuery": rubro.consulta_google,
                "languageCode": "es",
                **({"regionCode": self._pais} if self._pais else {}),
                "pageSize": 20,
                # Restriction, not bias: results outside the cell are not
                # returned (and not paid for). A bias let a Baradero sweep
                # bring San Pedro gyms.
                "locationRestriction": {
                    "rectangle": {
                        "low": {"latitude": celda.lat_min, "longitude": celda.lon_min},
                        "high": {"latitude": celda.lat_max, "longitude": celda.lon_max},
                    }
                },
                **filtros,
            }
            if rubro.tipo_google:
                cuerpo["includedType"] = rubro.tipo_google
            else:
                # Without a type there is nothing to filter strictly by.
                cuerpo.pop("strictTypeFiltering", None)
            if token:
                cuerpo["pageToken"] = token

            r = await self._cliente.post(ENDPOINT, json=cuerpo)
            self._contar_request()

            if r.status_code == 429:
                log.warning("Google devolvió 429, esperando 10s")
                await asyncio.sleep(10)
                continue
            if r.status_code != 200:
                log.error("Google %s: %s", r.status_code, r.text[:300])
                r.raise_for_status()

            datos = r.json()
            negocios.extend(self._parsear(p) for p in datos.get("places", []))

            token = datos.get("nextPageToken")
            if not token:
                break
            await asyncio.sleep(0.5)

        return [n for n in negocios if n is not None]

    def _parsear(self, place: dict) -> NegocioCrudo | None:
        nombre = place.get("displayName", {}).get("text")
        if not nombre:
            return None
        # Un local cerrado definitivamente no es un lead.
        if place.get("businessStatus") == "CLOSED_PERMANENTLY":
            return None

        ubicacion = place.get("location", {})
        redes: dict[str, str] = {}
        sitio_web = None

        if url := place.get("websiteUri"):
            tipo, limpia = clasificar_url(url)
            if tipo == "web":
                sitio_web = limpia
            elif tipo:
                # El campo "sitio web" de Google apuntando a un Instagram.
                # Ese es el lead que estamos buscando.
                redes[tipo] = limpia

        resenas = _resenas(place)
        return NegocioCrudo(
            place_id=place["id"],
            nombre=nombre,
            lat=ubicacion.get("latitude"),
            lon=ubicacion.get("longitude"),
            direccion=place.get("formattedAddress"),
            telefono=place.get("internationalPhoneNumber"),
            sitio_web=sitio_web,
            redes=redes,
            vitalidad=vitalidad_de_google(place.get("businessStatus"), resenas),
            ficha={columna: leer(place) for columna, leer in FICHA.items()},
            resenas=resenas,
        )
