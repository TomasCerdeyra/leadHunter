"""A Google sweep launched by hand: one city, a request budget, optional rubros.

Google bills every request and the free tier is ~900 a month, so the owner
decides where they go (S9-S12). A sweep:

1. runs only the selected rubros (none selected = the whole catalog) that are
   not fully swept yet in that city;
2. starts each rubro left half-way at the cell where it stopped;
3. stops at `min(budget, what is left today, what is left this month)`
   requests and saves where it stopped, so the city can be resumed later.

There is no obligation to finish a city. The work loop never calls this: only
the panel does (and tests).
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from .. import objetivos as objetivos_mod
from ..config import Proveedor as ProveedorConfig
from ..config import get_config
from ..logging_setup import get_logger
from . import motor
from . import rubros as catalogo
from .base import NIVELES_PRECIO, ParametrosBusqueda

log = get_logger(__name__)


@dataclass
class ResultadoBarrido:
    ciudad: str
    requests: int = 0
    encontrados: int = 0
    nuevos: int = 0
    rubros_terminados: list[str] = field(default_factory=list)
    # Selected rubros still not finished after this run.
    pendientes: list[str] = field(default_factory=list)
    avance: dict | None = None
    mensaje: str = ""
    # True when every selected rubro is fully swept in the city.
    completo: bool = False


def normalizar_rubros(rubros: list[str] | None) -> list[str]:
    """Catalog keys in catalog order. Empty or None means the whole catalog."""
    elegidos = [r.strip() for r in (rubros or []) if r and r.strip()]
    desconocidos = [r for r in elegidos if r not in catalogo.RUBROS]
    if desconocidos:
        raise ValueError(f"No existe el rubro {', '.join(desconocidos)} en el catálogo")
    return [clave for clave in catalogo.RUBROS if clave in elegidos]


def normalizar_parametros(
    incluir_sin_local: bool = False,
    calificacion_minima: float | None = None,
    niveles_precio: list[str] | None = None,
    abierto_ahora: bool = False,
    tipo_estricto: bool = False,
) -> ParametrosBusqueda | None:
    """Validated search filters (S4), or None when nothing was chosen.

    Raises ValueError with a message for the owner when a value is not one
    Google accepts: better to say so than to spend requests on a refused search.
    """
    if calificacion_minima is not None:
        if not 0 <= calificacion_minima <= 5 or (calificacion_minima * 2) % 1:
            raise ValueError(
                "La calificación mínima tiene que ir de 0 a 5, de a medio punto "
                f"(llegó {calificacion_minima:g})."
            )
        calificacion_minima = float(calificacion_minima)
    elegidos = [n.strip() for n in (niveles_precio or []) if n and n.strip()]
    desconocidos = [n for n in elegidos if n not in NIVELES_PRECIO]
    if desconocidos:
        raise ValueError(f"No existe el nivel de precio {', '.join(desconocidos)}")
    niveles = tuple(n for n in NIVELES_PRECIO if n in elegidos)
    parametros = ParametrosBusqueda(
        incluir_sin_local=bool(incluir_sin_local),
        calificacion_minima=calificacion_minima,
        niveles_precio=niveles,
        abierto_ahora=bool(abierto_ahora),
        tipo_estricto=bool(tipo_estricto),
    )
    return parametros if parametros.cuerpo() else None


def uso_de_google() -> dict:
    """Google requests used, cap and remaining, for today and this month."""
    from ..cuota import consumo_del_mes
    from ..db import consumo_hoy, sesion

    c = get_config()
    with sesion() as s:
        hoy = consumo_hoy(s, "google")
    mes = consumo_del_mes("google")
    return {
        "mes": {
            "usados": mes,
            "tope": c.google_cuota_mensual,
            "quedan": max(0, c.google_cuota_mensual - mes),
        },
        "hoy": {
            "usados": hoy,
            "tope": c.google_cuota_diaria,
            "quedan": max(0, c.google_cuota_diaria - hoy),
        },
    }


def presupuesto_efectivo(pedido: int) -> tuple[int, str | None]:
    """How many requests this sweep may really spend, and why it is zero if so."""
    uso = uso_de_google()
    if uso["mes"]["quedan"] <= 0:
        return 0, (
            f"Ya se usaron los {uso['mes']['tope']} pedidos de Google de este mes. "
            "Se puede volver a barrer el mes que viene."
        )
    if uso["hoy"]["quedan"] <= 0:
        return 0, (
            f"Ya se usaron los {uso['hoy']['tope']} pedidos de Google de hoy. "
            "Se puede seguir mañana."
        )
    return max(0, min(pedido, uso["hoy"]["quedan"], uso["mes"]["quedan"])), None


def base_llena() -> tuple[bool, float]:
    """¿La base de Supabase está por reventar? Devuelve (frenar, porcentaje)."""
    from ..db import sesion, tamanio_base_mb

    c = get_config()
    with sesion() as s:
        mb = tamanio_base_mb(s)
    if mb <= 0:  # el motor no sabe decirlo (SQLite en los tests)
        return False, 0.0
    porcentaje = mb / 500 * 100
    return porcentaje >= c.freno_base_por_ciento, porcentaje


def pendientes_de(ciudad: str, seleccion: list[str]) -> list[str]:
    """Selected rubros not yet fully swept in the city (whole catalog if empty)."""
    objetivo = objetivos_mod.buscar(objetivos_mod.cargar(), ciudad)
    completos = set(objetivo.rubros_completos) if objetivo else set()
    return [r for r in (seleccion or list(catalogo.RUBROS)) if r not in completos]


MODOS = ("rubros", "zona")


def zona_terminada(ciudad: str) -> bool:
    """True when a zone sweep of the city already searched every cell."""
    objetivo = objetivos_mod.buscar(objetivos_mod.cargar(), ciudad)
    return objetivo is not None and objetivo.zona_pendiente == []


def _etiqueta(clave: str) -> str:
    rubro = catalogo.RUBROS.get(clave)
    return rubro.etiqueta if rubro else clave


async def barrer_ciudad(
    ciudad: str,
    presupuesto: int,
    rubros: list[str] | None = None,
    informar: Callable[[str], None] | None = None,
    parametros: ParametrosBusqueda | None = None,
    modo: str = "rubros",
) -> ResultadoBarrido:
    """Sweep `ciudad` with Google, spending at most `presupuesto` requests.

    `parametros` are the optional search filters sent in every request of this
    sweep (None = none, exactly as before). `modo="zona"` sweeps the whole zone
    instead of rubro by rubro (see docs/barrido-google.md): it takes no rubros and
    no filters.
    """
    if modo not in MODOS:
        raise ValueError(f"No existe el modo de barrido {modo!r}")
    if modo == "zona":
        if rubros or parametros:
            raise ValueError(MENSAJE_ZONA_SIN_FILTROS)
        return await _barrer_por_zona(ciudad, presupuesto, informar)
    seleccion = normalizar_rubros(rubros)
    resultado = ResultadoBarrido(ciudad=ciudad)

    pendientes = pendientes_de(ciudad, seleccion)
    if not pendientes:
        resultado.completo = True
        resultado.mensaje = (
            f"Los rubros elegidos ya están barridos en {ciudad}: no se mandó ningún pedido. "
            "Para barrerla otra vez de cero, usá «reiniciar»."
        )
        return resultado

    tope, motivo = presupuesto_efectivo(presupuesto)
    if tope <= 0:
        resultado.pendientes = pendientes
        resultado.mensaje = motivo or "El presupuesto tiene que ser de al menos un pedido."
        return resultado

    frenar, porcentaje = base_llena()
    if frenar:
        resultado.pendientes = pendientes
        resultado.mensaje = (
            f"La base está al {porcentaje:.0f}%: no se barre para no llenarla. "
            "Liberá espacio (Acciones → Liberar espacio en la base) y probá de nuevo."
        )
        return resultado

    objetivo = objetivos_mod.asegurar(ciudad)
    progreso = {"completos": list(objetivo.rubros_completos), "en_curso": dict(objetivo.en_curso)}
    log.info(
        "Barrido de %s: %d pedidos como mucho, %d rubros pendientes",
        objetivo.ciudad,
        tope,
        len(pendientes),
    )

    proveedor = motor.crear_proveedor(ProveedorConfig.GOOGLE, limite_requests=tope)
    proveedor.parametros = parametros
    try:
        prospeccion = await motor.barrer_zona(
            objetivo.ciudad,
            proveedor=proveedor,
            rubros=pendientes,
            progreso=progreso,
            informar=informar,
        )
    finally:
        await proveedor.cerrar()

    objetivos_mod.registrar_barrido(
        objetivo.ciudad,
        prospeccion.nuevos,
        prospeccion.rubros_terminados,
        prospeccion.avance,
        seleccion,
        celdas=prospeccion.celdas,
        requests=prospeccion.requests,
    )

    resultado.ciudad = objetivo.ciudad
    resultado.requests = prospeccion.requests
    resultado.encontrados = prospeccion.encontrados
    resultado.nuevos = prospeccion.nuevos
    resultado.rubros_terminados = prospeccion.rubros_terminados
    resultado.avance = prospeccion.avance
    resultado.pendientes = [r for r in pendientes if r not in prospeccion.rubros_terminados]
    resultado.completo = not resultado.pendientes

    if resultado.completo:
        resultado.mensaje = (
            f"{objetivo.ciudad}: barrido terminado con {resultado.requests} pedidos, "
            f"{resultado.nuevos} negocios nuevos."
        )
    else:
        donde = ""
        if prospeccion.avance:
            a = prospeccion.avance
            donde = (
                f" Quedó en {_etiqueta(a['rubro'])}, celda {a['celda'] + 1}"
                f"/{a.get('celdas') or '?'}."
            )
        motivo = f" ({prospeccion.corte})" if prospeccion.corte else ""
        resultado.mensaje = (
            f"{objetivo.ciudad}: se usaron {resultado.requests} pedidos y entraron "
            f"{resultado.nuevos} negocios nuevos{motivo}.{donde} "
            f"Faltan {len(resultado.pendientes)} rubros; se puede retomar cuando quieras."
        )
    log.info(resultado.mensaje)
    return resultado


MENSAJE_ZONA_SIN_FILTROS = (
    "El barrido por zona trae todo y se filtra después en la base: no lleva rubros "
    "ni filtros de búsqueda. Para elegirlos, usá el barrido por rubros."
)


async def _barrer_por_zona(
    ciudad: str, presupuesto: int, informar: Callable[[str], None] | None
) -> ResultadoBarrido:
    """The zone sweep: same budget, database and resume rules as by rubro."""
    resultado = ResultadoBarrido(ciudad=ciudad)
    if zona_terminada(ciudad):
        resultado.completo = True
        resultado.mensaje = (
            f"La zona de {ciudad} ya está barrida entera: no se mandó ningún pedido. "
            "Para barrerla otra vez de cero, usá «reiniciar»."
        )
        return resultado

    tope, motivo = presupuesto_efectivo(presupuesto)
    if tope <= 0:
        resultado.mensaje = motivo or "El presupuesto tiene que ser de al menos un pedido."
        return resultado

    frenar, porcentaje = base_llena()
    if frenar:
        resultado.mensaje = (
            f"La base está al {porcentaje:.0f}%: no se barre para no llenarla. "
            "Liberá espacio (Acciones → Liberar espacio en la base) y probá de nuevo."
        )
        return resultado

    objetivo = objetivos_mod.asegurar(ciudad)
    log.info("Barrido por zona de %s: %d pedidos como mucho", objetivo.ciudad, tope)

    proveedor = motor.crear_proveedor(ProveedorConfig.GOOGLE, limite_requests=tope)
    proveedor.modo = "zona"
    try:
        prospeccion = await motor.barrer_zona(
            objetivo.ciudad,
            proveedor=proveedor,
            progreso={"zona_pendiente": objetivo.zona_pendiente},
            informar=informar,
        )
    finally:
        await proveedor.cerrar()

    pendiente = prospeccion.zona_pendiente or []
    objetivos_mod.registrar_barrido(
        objetivo.ciudad,
        prospeccion.nuevos,
        [],
        None,
        [],
        celdas=prospeccion.celdas,
        requests=prospeccion.requests,
        modo="zona",
        zona_pendiente=pendiente,
    )

    resultado.ciudad = objetivo.ciudad
    resultado.requests = prospeccion.requests
    resultado.encontrados = prospeccion.encontrados
    resultado.nuevos = prospeccion.nuevos
    resultado.completo = not pendiente
    if resultado.completo:
        resultado.mensaje = (
            f"{objetivo.ciudad}: zona barrida entera con {resultado.requests} pedidos, "
            f"{resultado.nuevos} negocios nuevos."
        )
    else:
        motivo = f" ({prospeccion.corte})" if prospeccion.corte else ""
        resultado.mensaje = (
            f"{objetivo.ciudad}: se usaron {resultado.requests} pedidos y entraron "
            f"{resultado.nuevos} negocios nuevos{motivo}. Quedan {len(pendiente)} celdas "
            "de la zona; se puede retomar cuando quieras."
        )
    log.info(resultado.mensaje)
    return resultado
