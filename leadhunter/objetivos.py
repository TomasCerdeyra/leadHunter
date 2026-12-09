"""Las ciudades barridas y hasta dónde llegó el barrido de cada una.

Desde que la prospección es manual (S12) el agente no elige ciudades ni se
expande solo: el dueño larga un barrido de Google desde el panel con una ciudad,
un tope de pedidos y, si quiere, algunos rubros. Este archivo es el registro de
esas ciudades y de su avance:

- `rubros_completos`: los rubros que ya se barrieron enteros en la ciudad.
- `en_curso`: para cada rubro que quedó a medias, la próxima celda a buscar.

Con eso un barrido nuevo de la misma ciudad no paga dos veces un par
(rubro, celda) ya terminado, y no hay obligación de terminar una ciudad.

Vive en un JSON editable y no en la base porque se lee con la base caída y
porque es chico. Los archivos viejos (con cooldown, turno forzado, el par
`avance` o el objetivo por rubro) se migran solos al cargar.
"""

import json
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime

from .config import RAIZ
from .logging_setup import get_logger

log = get_logger(__name__)

ARCHIVO = RAIZ / "objetivos.json"

# Cities appear here when the owner sweeps them for the first time.
OBJETIVOS_INICIALES: list[dict] = []


@dataclass
class Objetivo:
    ciudad: str
    ultima_corrida: str | None = None
    leads_totales: int = 0
    # Kept for old files and the `/api/objetivos` toggle; no loop reads it now.
    activo: bool = True
    origen: str = "manual"
    historial: list[str] = field(default_factory=list)
    # Rubros fully swept in this city (catalog keys).
    rubros_completos: list[str] = field(default_factory=list)
    # Rubro interrupted mid-way -> next cell to search.
    en_curso: dict[str, int] = field(default_factory=dict)
    # How many grid cells one rubro takes in this city (None until swept once).
    celdas: int | None = None
    # The rubros of the last sweep; empty means the whole catalog. "Retomar"
    # relaunches with these.
    ultimos_rubros: list[str] = field(default_factory=list)
    # How the last sweep searched: "rubros" or "zona". «Retomar» repeats it.
    ultimo_modo: str = "rubros"
    # Zone sweep: cells not searched yet, as [lat_min, lon_min, lat_max,
    # lon_max]. None = never swept by zone; [] = the whole zone is done.
    zona_pendiente: list[list[float]] | None = None
    # The place itself, fixed when it is first looked up: its country code and
    # its box as [south, west, north, east]. None on cities saved before that.
    pais: str | None = None
    caja: list[float] | None = None

    @property
    def fecha_ultima(self) -> datetime | None:
        if not self.ultima_corrida:
            return None
        try:
            return datetime.fromisoformat(self.ultima_corrida)
        except ValueError:
            return None

    def dias_desde_ultima(self) -> int | None:
        fecha = self.fecha_ultima
        return (datetime.now() - fecha).days if fecha else None


_CAMPOS = {f.name for f in fields(Objetivo)}


def cargar() -> list[Objetivo]:
    if not ARCHIVO.exists():
        log.info("No había objetivos.json, creando uno vacío")
        guardar([Objetivo(**o) for o in OBJETIVOS_INICIALES])
    datos = json.loads(ARCHIVO.read_text(encoding="utf-8"))
    return _migrar(datos)


def _migrar_avance(objetivo: Objetivo, avance: dict) -> None:
    """The old single `{"rubro", "celda"}` pair becomes per-rubro progress.

    The old sweep walked the whole catalog in order, so every rubro before the
    saved one was already finished.
    """
    from .prospeccion import rubros as catalogo

    rubro = avance["rubro"]
    for clave in catalogo.RUBROS:
        if clave == rubro:
            break
        if clave not in objetivo.rubros_completos:
            objetivo.rubros_completos.append(clave)
    objetivo.en_curso[rubro] = int(avance.get("celda") or 0)


def _migrar(datos: list[dict]) -> list[Objetivo]:
    """Colapsa los objetivos viejos (rubro, ciudad) a uno por ciudad.

    Un archivo viejo podía tener cinco filas de "X en La Plata". Sin esto, cargar
    reventaría con `TypeError: unexpected keyword argument 'rubro'` y el agente
    no arrancaría más. Se conserva la corrida más vieja de cada ciudad.
    """
    por_ciudad: dict[str, Objetivo] = {}
    hubo_migracion = False

    for fila in datos:
        fila = dict(fila)
        if "rubro" in fila:
            fila.pop("rubro")
            hubo_migracion = True
        avance = fila.pop("avance", None)
        # Fields of older versions (cooldown turn, ...) are dropped, not fatal.
        desconocidos = set(fila) - _CAMPOS
        for clave in desconocidos:
            fila.pop(clave)
        hubo_migracion = hubo_migracion or bool(desconocidos) or avance is not None
        ciudad = fila["ciudad"]
        objetivo = Objetivo(**fila)
        if avance and avance.get("rubro"):
            _migrar_avance(objetivo, avance)
        anterior = por_ciudad.get(ciudad)
        if anterior is None:
            por_ciudad[ciudad] = objetivo
            continue
        # Se queda con la corrida MÁS VIEJA (o "nunca") y suma los leads.
        if anterior.ultima_corrida and (
            objetivo.ultima_corrida is None or objetivo.ultima_corrida < anterior.ultima_corrida
        ):
            anterior.ultima_corrida = objetivo.ultima_corrida
        anterior.leads_totales += objetivo.leads_totales
        anterior.activo = anterior.activo or objetivo.activo

    objetivos = list(por_ciudad.values())
    if hubo_migracion:
        log.info(
            "Objetivos migrados: de %d filas (rubro, ciudad) a %d ciudades",
            len(datos),
            len(objetivos),
        )
        guardar(objetivos)
    return objetivos


async def motivo_por_el_que_no_sirve(ciudad: str) -> str | None:
    """Devuelve por qué `ciudad` no sirve como objetivo, o None si está bien.

    Dos chequeos, de más barato a más caro:

    1. Que no sea un rubro. Es el error que ya pasó: el botón de sugerencias del
       panel mandaba el rubro en el lugar de la ciudad y así entró "veterinaria".
       Nominatim no lo atajaría — le pedís "veterinaria" en Argentina y te
       devuelve alguna veterinaria concreta con su bounding box de treinta
       metros, así que la corrida "funciona" y trae cero.
    2. Que Nominatim lo ubique. Si no lo encuentra, el agente iba a fallar igual
       pero recién al llegarle el turno, horas después y desde el log.
    """
    from .prospeccion.rubros import RUBROS

    limpio = ciudad.strip().lower()
    if not limpio:
        return "Falta la ciudad"

    # Sólo la primera parte: "Baradero, Buenos Aires" tiene que pasar.
    primera = limpio.split(",")[0].strip()
    for rubro in RUBROS.values():
        if primera in {rubro.clave, rubro.etiqueta.lower(), *rubro.sinonimos}:
            return (
                f"{ciudad!r} es un rubro, no una ciudad. Los objetivos son "
                "ciudades: se barren enteras y el rubro se asigna solo."
            )

    from .pais import pais_de_busqueda
    from .prospeccion.geo import geocodificar

    try:
        await geocodificar(ciudad, pais_de_busqueda())
    except ValueError:
        return f"No se encontró {ciudad!r} como lugar. Revisá cómo está escrito."
    except Exception as e:  # noqa: BLE001 - Nominatim caído no debe bloquear la carga
        log.warning("No se pudo verificar %r contra Nominatim: %s", ciudad, e)
    return None


def guardar(objetivos: list[Objetivo]) -> None:
    ARCHIVO.write_text(
        json.dumps([asdict(o) for o in objetivos], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def buscar(objetivos: list[Objetivo], ciudad: str) -> Objetivo | None:
    """The city as stored, matched without caring about case or spaces."""
    clave = ciudad.strip().lower()
    return next((o for o in objetivos if o.ciudad.strip().lower() == clave), None)


def paises() -> dict[str, str]:
    """City (lowercase) -> its country code, for the cities that know theirs.

    Only reads: without an objetivos.json there is nothing to say, and creating
    one here would be a side effect of auditing.
    """
    if not ARCHIVO.exists():
        return {}
    return {o.ciudad.strip().lower(): o.pais for o in cargar() if o.pais}


def asegurar(
    ciudad: str, pais: str | None = None, caja: tuple[float, ...] | list[float] | None = None
) -> Objetivo:
    """The stored city, adding it first if it is new.

    `pais` and `caja` are the place picked in the panel; a city already stored
    keeps its own.
    """
    objetivos = cargar()
    objetivo = buscar(objetivos, ciudad)
    if objetivo is None:
        objetivo = Objetivo(
            ciudad=ciudad.strip(), pais=pais, caja=list(caja) if caja is not None else None
        )
        guardar(objetivos + [objetivo])
    return objetivo


async def zona_de(objetivo: Objetivo):
    """Where to sweep `objetivo`: its saved place, or looked up and then saved.

    A city swept before places were saved was found in Argentina, when that was
    the only country: without a country chosen it keeps being looked up there. A
    new one is looked up in the chosen country (`pais.pais_de_busqueda`), or
    anywhere when there is none.
    """
    from .pais import pais_de_busqueda
    from .prospeccion import motor
    from .prospeccion.base import Zona

    if objetivo.caja:
        return Zona(objetivo.ciudad, *objetivo.caja, pais=objetivo.pais or "")

    pais = pais_de_busqueda() or ("AR" if objetivo.ultima_corrida else "")
    zona = await motor.geocodificar(objetivo.ciudad, pais)
    objetivos = cargar()
    guardado = buscar(objetivos, objetivo.ciudad)
    if guardado is not None:
        guardado.pais = zona.pais or pais or None
        guardado.caja = [zona.lat_min, zona.lon_min, zona.lat_max, zona.lon_max]
        guardar(objetivos)
    return zona


def registrar_barrido(
    ciudad: str,
    leads_nuevos: int,
    terminados: list[str],
    avance: dict | None,
    seleccion: list[str],
    celdas: int | None = None,
    requests: int = 0,
    modo: str = "rubros",
    zona_pendiente: list[list[float]] | None = None,
) -> Objetivo:
    """Saves what one sweep did: finished rubros, where it stopped, leads."""
    objetivos = cargar()
    objetivo = buscar(objetivos, ciudad)
    if objetivo is None:
        objetivo = Objetivo(ciudad=ciudad.strip())
        objetivos.append(objetivo)
    ahora = datetime.now().isoformat(timespec="seconds")
    for rubro in terminados:
        if rubro not in objetivo.rubros_completos:
            objetivo.rubros_completos.append(rubro)
        objetivo.en_curso.pop(rubro, None)
    if avance and avance.get("rubro"):
        objetivo.en_curso[avance["rubro"]] = int(avance.get("celda") or 0)
    if celdas:
        objetivo.celdas = celdas
    objetivo.ultima_corrida = ahora
    objetivo.ultimos_rubros = list(seleccion)
    objetivo.ultimo_modo = modo
    if modo == "zona":
        objetivo.zona_pendiente = list(zona_pendiente or [])
    objetivo.leads_totales += leads_nuevos
    objetivo.historial.append(f"{ahora}: {leads_nuevos} nuevos con {requests} pedidos")
    objetivo.historial = objetivo.historial[-10:]  # no crece para siempre
    guardar(objetivos)
    return objetivo


def reiniciar_progreso(ciudad: str) -> None:
    """Forget what was swept in a city so it can be swept from scratch.

    Leads already found stay in the database and in `leads_totales`.
    """
    objetivos = cargar()
    objetivo = buscar(objetivos, ciudad)
    if objetivo is None:
        raise ValueError(f"No existe {ciudad!r} entre las ciudades barridas")
    objetivo.rubros_completos = []
    objetivo.en_curso = {}
    objetivo.zona_pendiente = None
    guardar(objetivos)
    log.info("Progreso de barrido reiniciado para %s", objetivo.ciudad)
