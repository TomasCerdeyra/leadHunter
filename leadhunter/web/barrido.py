"""The panel's «Barrido» section: launch a budgeted Google sweep and follow it.

The owner picks a city, how many requests to spend and, optionally, rubros
(S9-S11). The sweep itself lives in `prospeccion/barrido.py`; this module only
validates the request, runs it in the background and reports how it goes.

**Background, one at a time.** A sweep takes minutes. It reuses the `Corridas`
machinery of the Acciones page (`acciones.py`): its own thread and event loop,
so the sync database writes it does per Google request never freeze the panel
or the audit loop, and a compare-and-swap lock so a second launch, even from
another tab, is rejected instead of spending requests twice. It is a separate
`Corridas` instance: a sweep and a one-off action do not block each other.
"""

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import literal, select

from .. import objetivos as objetivos_mod
from ..auditoria import proceso as auditoria_proceso
from ..config import get_config
from ..logging_setup import get_logger
from ..prospeccion import barrido, en_vivo
from ..prospeccion import rubros as catalogo
from ..prospeccion.base import NIVELES_PRECIO
from .acciones import Accion, Contexto, Corridas, Resultado
from .estado_base import BaseCaida, base, como_dict

log = get_logger(__name__)

PRESUPUESTO_POR_DEFECTO = 100
# How many pending leads the post-sweep website review takes, at least. Older
# pending leads go too: they were waiting for the same review.
LIMITE_REVISION = 250


def nuevo_registro() -> Corridas:
    return Corridas()


# One per process: the panel and the loop share it.
BARRIDO = nuevo_registro()

router = APIRouter()


class LugarElegido(BaseModel):
    """One of the options `/api/lugares` gave, as the owner picked it."""

    nombre: str = Field(min_length=1, max_length=120)
    pais: str = Field(pattern=r"^[A-Za-z]{2}$")
    caja: list[float] = Field(min_length=4, max_length=4)  # south, west, north, east

    @field_validator("caja")
    @classmethod
    def _caja_valida(cls, v: list[float]) -> list[float]:
        sur, oeste, norte, este = v
        if not (-90 <= sur < norte <= 90 and -180 <= oeste < este <= 180):
            raise ValueError("la caja del lugar no es válida")
        return v


class PedidoBarrido(BaseModel):
    ciudad: str
    # The place picked among the options; None = look the name up.
    lugar: LugarElegido | None = None
    presupuesto: int = PRESUPUESTO_POR_DEFECTO
    # "rubros" (Text Search rubro by rubro) or "zona" (the whole zone, rubro
    # taken from the Google type; see docs/barrido-google.md).
    modo: str = "rubros"
    # Empty = the whole catalog.
    rubros: list[str] = []
    # Optional Text Search filters (S4); the defaults send nothing.
    incluir_sin_local: bool = False
    calificacion_minima: float | None = None
    niveles_precio: list[str] = []
    abierto_ahora: bool = False
    tipo_estricto: bool = False


class CiudadPedida(BaseModel):
    ciudad: str


def _falta_google() -> str | None:
    if get_config().google_habilitado:
        return None
    return (
        "Falta GOOGLE_MAPS_API_KEY en el .env: sin key no se puede barrer. Se crea en "
        "console.cloud.google.com con billing habilitado, y después se reinicia el servicio."
    )


def _fila(o: objetivos_mod.Objetivo) -> dict:
    total = len(catalogo.RUBROS)
    completos = [r for r in o.rubros_completos if r in catalogo.RUBROS]
    return {
        "ciudad": o.ciudad,
        "rubros_completos": len(completos),
        "rubros_total": total,
        "completos": completos,
        "en_curso": [
            {
                "rubro": rubro,
                "etiqueta": catalogo.RUBROS[rubro].etiqueta if rubro in catalogo.RUBROS else rubro,
                "celda": celda,
                "celdas": o.celdas,
            }
            for rubro, celda in o.en_curso.items()
        ],
        "leads": o.leads_totales,
        "ultima_corrida": o.ultima_corrida,
        "ultimos_rubros": o.ultimos_rubros,
        "ultimo_modo": o.ultimo_modo,
        "zona": {
            "empezada": o.zona_pendiente is not None,
            "terminada": o.zona_pendiente == [],
            "celdas_pendientes": len(o.zona_pendiente or []),
        },
        # Selected rubros of the last sweep still pending: 0 = nothing to resume.
        "pendientes": (
            int(bool(o.zona_pendiente))
            if o.ultimo_modo == "zona"
            else len(barrido.pendientes_de(o.ciudad, o.ultimos_rubros))
        ),
    }


@router.get("/api/barrido")
def estado_del_barrido():
    """Everything the section needs: key, quota, cities and the running sweep.

    Answers 200 with the database down: the cities come from objetivos.json and
    the quota usage travels as `null` ("could not read", not zero).
    """
    motivo = _falta_google()
    salida = {
        "google": {"habilitado": motivo is None, "motivo": motivo or ""},
        "uso": None,
        "base": {"disponible": True},
        "presupuesto_por_defecto": PRESUPUESTO_POR_DEFECTO,
        "rubros": [{"clave": r.clave, "etiqueta": r.etiqueta} for r in catalogo.RUBROS.values()],
        "niveles_precio": [{"clave": k, "etiqueta": v} for k, v in NIVELES_PRECIO.items()],
        "ciudades": sorted(
            (_fila(o) for o in objetivos_mod.cargar()),
            key=lambda f: f["ultima_corrida"] or "",
            reverse=True,
        ),
        "corrida": _corrida(),
    }
    try:
        with base():
            salida["uso"] = barrido.uso_de_google()
    except BaseCaida as e:
        salida["base"] = como_dict(e)
    return salida


def _corrida() -> dict:
    """The running sweep, plus where a zone sweep is for the live map."""
    return {**BARRIDO.como_dict(), "zona_en_vivo": en_vivo.estado()}


@router.get("/api/barrido/estado")
def estado_de_la_corrida():
    """How the running sweep is going. Polled every few seconds: no database."""
    return _corrida()


@router.post("/api/barrido", status_code=202)
async def largar_barrido(pedido: PedidoBarrido):
    """Validates and launches the sweep in the background; progress is polled."""
    motivo = _falta_google()
    if motivo:
        raise HTTPException(400, motivo)
    if pedido.presupuesto < 1:
        raise HTTPException(400, "El presupuesto tiene que ser de al menos un pedido.")
    ciudad = pedido.ciudad.strip()
    if not ciudad:
        raise HTTPException(400, "Falta la ciudad")
    if pedido.modo not in barrido.MODOS:
        raise HTTPException(400, f"No existe el modo de barrido «{pedido.modo}».")
    try:
        seleccion = barrido.normalizar_rubros(pedido.rubros)
        parametros = barrido.normalizar_parametros(
            pedido.incluir_sin_local,
            pedido.calificacion_minima,
            pedido.niveles_precio,
            pedido.abierto_ahora,
            pedido.tipo_estricto,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if pedido.modo == "zona" and (seleccion or parametros):
        raise HTTPException(400, barrido.MENSAJE_ZONA_SIN_FILTROS)
    if BARRIDO.ocupado:
        raise HTTPException(409, "Ya hay un barrido corriendo. Esperá a que termine.")

    if pedido.lugar is not None:
        ciudad = pedido.lugar.nombre.strip()
    existente = objetivos_mod.buscar(objetivos_mod.cargar(), ciudad)
    if existente is None and pedido.lugar is not None:
        # Picked from what Nominatim answered: it is a place, and this one.
        objetivos_mod.asegurar(ciudad, pedido.lugar.pais.upper(), pedido.lugar.caja)
    elif existente is None:
        # A typo or a rubro typed as a city would spend requests on nothing.
        motivo = await objetivos_mod.motivo_por_el_que_no_sirve(ciudad)
        if motivo:
            raise HTTPException(400, motivo)
    else:
        ciudad = existente.ciudad

    if pedido.modo == "zona" and barrido.zona_terminada(ciudad):
        return JSONResponse(
            status_code=200,
            content={
                "ok": True,
                "lanzado": False,
                "mensaje": f"La zona de {ciudad} ya está barrida entera: no se mandó "
                "ningún pedido. Para barrerla otra vez de cero, usá «reiniciar».",
            },
        )
    if pedido.modo == "rubros" and not barrido.pendientes_de(ciudad, seleccion):
        return JSONResponse(
            status_code=200,
            content={
                "ok": True,
                "lanzado": False,
                "mensaje": f"Los rubros elegidos ya están barridos en {ciudad}: no se "
                "mandó ningún pedido. Para barrerla otra vez de cero, usá «reiniciar».",
            },
        )

    # Checked before starting the thread: with the database down the error
    # would surface as "the sweep failed" instead of "Supabase is down".
    with base() as s:
        s.execute(select(literal(1))).scalar()
    tope, por_que = barrido.presupuesto_efectivo(pedido.presupuesto)
    if tope <= 0:
        raise HTTPException(400, por_que or "No quedan pedidos de Google.")

    async def correr(ctx: Contexto) -> Resultado:
        # Cleared here, once this sweep owns the lock: the live map must not show
        # the previous sweep's cells under this one, and a launch rejected
        # because another sweep runs must not blank that one's map.
        en_vivo.limpiar()
        r = await barrido.barrer_ciudad(
            ciudad,
            pedido.presupuesto,
            rubros=seleccion,
            informar=ctx.progreso,
            parametros=parametros,
            modo=pedido.modo,
        )
        detalle = []
        if r.nuevos:
            # The phone, email and social profiles come from reviewing each
            # website: done here so the sweep's leads are ready when it ends,
            # without waiting for `leadhunter servicio`. No Google request.
            ctx.progreso(f"Revisando las webs de {r.nuevos} negocios nuevos")
            try:
                revision = await auditoria_proceso.auditar_pendientes(
                    limite=max(r.nuevos, LIMITE_REVISION)
                )
                detalle.append(
                    f"Webs revisadas: {revision.procesados} ({revision.vendibles} para contactar)"
                )
            except Exception as e:  # noqa: BLE001 - the sweep itself is already saved
                log.error("Falló la revisión de webs después del barrido: %s", e)
                detalle.append(
                    f"No se pudieron revisar las webs ({e}); se puede correr «leadhunter auditar»."
                )
        if r.rubros_terminados:
            detalle.append("Rubros terminados: " + ", ".join(r.rubros_terminados))
        if r.pendientes:
            detalle.append(f"Rubros que faltan: {len(r.pendientes)}")
        return Resultado(titulo=r.mensaje, detalle=detalle)

    accion = Accion(
        clave="barrido",
        nombre=f"Barrido de {ciudad}",
        que_hace="",
        consecuencia="",
        correr=correr,
    )
    ctx = Contexto({"ciudad": ciudad}, False, BARRIDO.progreso)
    if not BARRIDO.largar(accion, ctx):
        raise HTTPException(409, "Ya hay un barrido corriendo. Esperá a que termine.")
    log.info("Barrido de %s largado desde el panel (hasta %d pedidos)", ciudad, tope)
    return {"ok": True, "lanzado": True, "ciudad": ciudad, "presupuesto": tope}


@router.post("/api/barrido/reiniciar")
def reiniciar(pedido: CiudadPedida):
    """Forget what was swept in a city so the next sweep starts from scratch."""
    corrida = BARRIDO.como_dict()
    if corrida["corriendo"] and corrida["nombre"] == f"Barrido de {pedido.ciudad}":
        raise HTTPException(409, "Esa ciudad se está barriendo ahora. Esperá a que termine.")
    try:
        objetivos_mod.reiniciar_progreso(pedido.ciudad)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    return {"ok": True}


@router.get("/api/lugares")
async def lugares(q: str = ""):
    """The places a name can be, for the owner to pick the one to sweep.

    Called once the name is written, never letter by letter: Nominatim's usage
    policy forbids autocomplete. Repeated searches are answered from memory.
    """
    from ..prospeccion.geo import buscar_lugares

    if not q.strip():
        return {"lugares": []}
    try:
        encontrados = await buscar_lugares(q)
    except Exception as e:  # noqa: BLE001 - without options the name still works
        log.warning("No se pudo buscar %r en Nominatim: %s", q, e)
        raise HTTPException(503, "No se pudo buscar el lugar. Probá de nuevo en un rato.") from e
    return {
        "lugares": [{"nombre": x.nombre, "pais": x.pais, "caja": list(x.caja)} for x in encontrados]
    }
