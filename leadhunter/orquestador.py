"""El proceso que queda prendido: audita la base de prospectos de corrido.

Todo vive en un único proceso y un único event loop: el bucle de trabajo y el
panel web. Dos procesos separados significarían dos conexiones al pooler de
Supabase sin ganar nada.

**El bucle sólo audita.** Revisa la web de cada lead que entró, sin parar,
mientras haya cola, y se duerme cuando no queda nada. Salir a buscar negocios
nuevos cuesta pedidos de Google (unos 900 por mes) y el dueño decide dónde
gastarlos: eso se larga a mano desde la sección «Barrido» del panel (ver
`prospeccion/barrido.py`). El bucle no elige ciudades ni se expande solo.

No hay tareas agendadas: la purga de datos vencidos se corre a mano
(`leadhunter purgar` o la acción del panel).
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sqlalchemy import func, or_, select

from .actividad import ACTIVIDAD
from .auditoria.proceso import auditar_pendientes
from .config import get_config
from .logging_setup import get_logger
from .models import EstadoLead, Lead

log = get_logger(__name__)


@dataclass
class ResultadoCiclo:
    objetivo: str = "—"
    encontrados: int = 0
    nuevos: int = 0
    auditados: int = 0
    vendibles: int = 0
    error: str | None = None

    def __str__(self) -> str:
        if self.error:
            return f"Ciclo con error en {self.objetivo}: {self.error}"
        return (
            f"{self.objetivo}: {self.nuevos} leads nuevos de {self.encontrados} encontrados, "
            f"{self.auditados} auditados ({self.vendibles} vendibles)"
        )


async def ciclo_completo(limite_auditoria: int = 250) -> ResultadoCiclo:
    """Una vuelta entera: auditar lo que está en cola.

    Ya no prospecta: buscar negocios se larga a mano desde el panel.
    """
    resultado = ResultadoCiclo(objetivo="auditoría")

    from .db import agente_encendido

    if not agente_encendido():
        log.info("Agente apagado desde el panel; se saltea el ciclo")
        resultado.objetivo = "(agente apagado)"
        return resultado

    try:
        ACTIVIDAD.empezar("Revisando sus webs", "ciclo a mano")
        auditoria = await auditar_pendientes(limite=limite_auditoria)
        resultado.auditados = getattr(auditoria, "procesados", 0)
        resultado.vendibles = getattr(auditoria, "vendibles", 0)
    except Exception as e:  # noqa: BLE001
        log.error("Falló la auditoría: %s", e)
        resultado.error = f"auditoría: {e}"[:200]

    ACTIVIDAD.terminar(str(resultado))
    log.info(str(resultado))
    return resultado


# --------------------------------------------------------------------------
# El bucle continuo
# --------------------------------------------------------------------------


# Cuántos fallos seguidos de la misma etapa hacen falta para avisar (log y panel).
# Tres a 15 minutos de pausa son ~45 minutos de estancamiento: suficiente para
# descartar un parpadeo de red y poco para enterarse el mismo día.
FALLOS_PARA_AVISAR = 3


@dataclass
class Paso:
    """Lo que hizo (o no) una vuelta del bucle.

    `fallas` es lo que se intentó y salió mal en ESTA vuelta, por etapa. Existe
    porque desde que una etapa rota ya no corta las siguientes (ver `un_paso`),
    una vuelta puede haber fallado auditando y prospectado bien: con un solo
    campo `que` eso se contaba como éxito liso.
    """

    que: str  # auditoria | apagado | pausa | sin_trabajo | error
    detalle: str = ""
    hubo_trabajo: bool = False
    fallas: dict[str, str] = field(default_factory=dict)

    def __str__(self) -> str:
        base = f"{self.que}: {self.detalle}" if self.detalle else self.que
        # Con que == "error" el detalle YA es la lista de fallas: no se repite.
        if self.que == "error" or not self.fallas:
            return base
        rotas = "; ".join(f"{etapa}: {motivo}" for etapa, motivo in self.fallas.items())
        return f"{base} (antes falló {rotas})"


def cola_pendiente() -> int:
    """Cuántos leads esperan auditoría.

    Es la misma cuenta con la que el bucle decide y la que muestra el panel.
    """
    from .db import sesion

    with sesion() as s:
        return (
            s.scalar(
                select(func.count(Lead.id)).where(
                    or_(
                        Lead.estado == EstadoLead.NUEVO,
                        Lead.estado == EstadoLead.ERROR_AUDITORIA,
                    ),
                    Lead.intentos_auditoria < 3,
                )
            )
            or 0
        )


async def _intentar(
    etapa: str,
    titulo: str,
    contexto: str,
    hacer: Callable[[], Awaitable[object]],
    fallas: dict[str, str],
) -> Paso | None:
    """Corre una etapa. Devuelve el `Paso` si anduvo; si falló, lo anota y sigue.

    Que anote en vez de propagar es todo el arreglo: antes una excepción de una
    etapa subía hasta `bucle_de_trabajo`, que dormía 15 minutos y reintentaba
    LA MISMA etapa desde el principio, y las siguientes no se alcanzaban nunca.
    """
    ACTIVIDAD.empezar(titulo, contexto)
    try:
        salida = str(await hacer())
    except Exception as e:  # noqa: BLE001 - una etapa rota no cancela las otras
        log.exception("Falló la etapa de %s", etapa)
        fallas[etapa] = str(e)[:200]
        ACTIVIDAD.terminar(f"error en {etapa}: {e}"[:200])
        return None
    ACTIVIDAD.terminar(salida)
    # `fallas` se copia: si esta etapa anduvo pero una anterior no, el bucle
    # tiene que enterarse igual para contar la racha.
    return Paso(etapa, salida, hubo_trabajo=True, fallas=dict(fallas))


async def un_paso() -> Paso:
    """Hace UNA cosa y vuelve. El bucle decide cuánto esperar según qué hizo.

    Es una unidad chica a propósito: entre paso y paso se vuelve a mirar si el
    agente sigue encendido, así apagarlo desde el panel corta en segundos.

    La única etapa es la auditoría: prospectar se larga a mano desde el panel.
    Si falla, se anota en `Paso.fallas` para que la racha la cuente.

    Una etapa pausada desde el panel se saltea entera, como si no tuviera cola.
    """
    from .db import interruptores

    # SQLAlchemy es sincrónico y cada consulta a Supabase desde Argentina son
    # ~300ms. Antes esto pasaba cada 6 horas y daba igual; ahora pasa en cada
    # vuelta del bucle, y el event loop es el MISMO que atiende el panel. Sin
    # `to_thread`, cada chequeo congela la interfaz.
    encendido, pausadas = await asyncio.to_thread(interruptores)
    if not encendido:
        return Paso("apagado", "el interruptor del panel está en off")

    por_auditar = await asyncio.to_thread(cola_pendiente)
    c = get_config()
    fallas: dict[str, str] = {}
    # Las etapas que esta vuelta ni intentó porque están frenadas a mano.
    en_pausa: list[str] = []

    # 1. Auditar lo que ya se encontró.
    if "auditoria" in pausadas:
        en_pausa.append("auditoría")
    elif por_auditar:
        paso = await _intentar(
            "auditoria",
            "Revisando sus webs",
            f"{por_auditar} en cola",
            lambda: auditar_pendientes(limite=c.lote_auditoria),
            fallas,
        )
        if paso is not None:
            return paso

    if fallas:
        # The only stage failed. The detail is what was tried.
        return Paso(
            "error",
            " | ".join(f"{etapa}: {motivo}" for etapa, motivo in fallas.items()),
            fallas=fallas,
        )
    if en_pausa:
        return Paso("pausa", f"en pausa desde el panel: {', '.join(en_pausa)}")
    # Nothing to audit. Prospecting is not the loop's job anymore (S12).
    return Paso(
        "sin_trabajo",
        "no hay leads por revisar; para buscar negocios nuevos, largá un barrido "
        "desde el panel (sección Barrido)",
    )


class RachaDeFallos:
    """Cuenta fallos consecutivos por etapa y avisa UNA sola vez por racha.

    El bucle atrapa toda excepción y sigue, que está bien para un mal día de
    Overture y mal para una caída persistente: si Nominatim se muere o Supabase
    corta, el bucle reintentaba cada 15 minutos para siempre y en silencio, y el
    único síntoma quedaba en un log que nadie mira.

    Un aviso por racha, no uno por fallo: a 15 minutos de pausa serían 96
    líneas por día en el log, que es la forma más rápida de que dejes de leerlas.
    """

    def __init__(self, tope: int = FALLOS_PARA_AVISAR) -> None:
        self._tope = tope
        self._cuenta: dict[str, int] = {}
        self._motivos: dict[str, str] = {}
        self._avisadas: set[str] = set()

    def fallo(self, etapa: str, motivo: str) -> str | None:
        n = self._cuenta.get(etapa, 0) + 1
        self._cuenta[etapa] = n
        self._motivos[etapa] = motivo
        if n < self._tope or etapa in self._avisadas:
            return None
        self._avisadas.add(etapa)
        return (
            f"{etapa}: {n} fallos seguidos ({motivo}). "
            "El agente sigue con las otras etapas, pero ésta no avanza."
        )

    def anduvo(self, etapa: str) -> str | None:
        """Resetea la racha. Devuelve el aviso de recuperación si se había avisado."""
        self._cuenta.pop(etapa, None)
        self._motivos.pop(etapa, None)
        if etapa not in self._avisadas:
            return None
        self._avisadas.discard(etapa)
        return f"{etapa} volvió a andar"

    def estancadas(self) -> list[dict]:
        """Las etapas que ya dispararon el aviso y todavía no se recuperaron.

        Si el bucle viene fallando hace rato, el panel lo tiene que poder decir:
        el log solo no lo mira nadie.
        """
        return [
            {"etapa": e, "fallos": self._cuenta.get(e, 0), "motivo": self._motivos.get(e, "")}
            for e in sorted(self._avisadas)
        ]


def _avisar_si_toca(texto: str | None) -> None:
    """Deja el aviso de estancamiento en el log, si hay uno. El panel lo ve por
    `RachaDeFallos.estancadas`."""
    if texto:
        log.warning("Aviso de estancamiento: %s", texto)


async def bucle_de_trabajo(
    vueltas: int | None = None,
    racha: RachaDeFallos | None = None,
) -> list[Paso]:
    """Trabaja sin parar mientras haya cola. `vueltas` existe para los tests.

    Un paso que falla no puede matar el bucle: el proveedor puede tener un mal
    día y Supabase puede cortar una conexión. Se anota y se sigue.

    `racha` se recibe de afuera: el servicio la crea, se la pasa acá y se la deja
    mirar al panel, así el estancamiento se ve en la pantalla y no sólo en el log.
    """
    c = get_config()
    pausas = {
        "apagado": c.pausa_apagado_seg,
        "sin_trabajo": c.pausa_esperando_seg,
        "error": c.pausa_esperando_seg,
    }
    hechos: list[Paso] = []
    racha = racha or RachaDeFallos()
    vuelta = 0

    while vueltas is None or vuelta < vueltas:
        vuelta += 1
        try:
            paso = await un_paso()
        except Exception as e:  # noqa: BLE001 - el bucle no se cae por un paso
            log.exception("Falló un paso del bucle")
            ACTIVIDAD.terminar(f"error: {e}")
            # Se anota como "bucle" y no como una etapa: lo que reventó pasó
            # antes de elegir etapa (el interruptor, la consulta de cola), o sea
            # que el sospechoso es Supabase. Es el caso que más callado se cae.
            paso = Paso("error", str(e)[:200], fallas={"bucle": str(e)[:200]})

        hechos.append(paso)

        for etapa, motivo in paso.fallas.items():
            _avisar_si_toca(racha.fallo(etapa, motivo))
        if paso.hubo_trabajo:
            _avisar_si_toca(racha.anduvo(paso.que))

        espera = (
            c.pausa_trabajando_seg
            if paso.hubo_trabajo
            else pausas.get(paso.que, c.pausa_esperando_seg)
        )
        if vueltas is not None and vuelta >= vueltas:
            break
        await asyncio.sleep(espera)

    return hechos


class Servicio:
    """Bucle de trabajo + panel en un solo proceso."""

    def __init__(self) -> None:
        self._c = get_config()
        self._servidor_web = None
        self._trabajo = None
        self._racha = RachaDeFallos()

    async def _al_arrancar(self) -> None:
        # El trabajo NO es una tarea programada: es un bucle que corre todo el
        # tiempo mientras haya cola (ver el docstring del módulo).
        self._trabajo = asyncio.create_task(bucle_de_trabajo(racha=self._racha))
        await self._levantar_panel()

        from .web import app as modulo_web

        # Con esto el panel ve las etapas estancadas sin depender del log.
        modulo_web.RACHA = self._racha
        log.info(
            "LeadHunter arrancó: trabaja de corrido mientras haya cola · panel en http://%s:%s",
            self._c.panel_host,
            self._c.panel_puerto,
        )

    async def _al_parar(self) -> None:
        if self._trabajo is not None:
            self._trabajo.cancel()
        if self._servidor_web is not None:
            self._servidor_web.should_exit = True
        log.info("Servicio detenido")

    async def _levantar_panel(self) -> None:
        """El panel corre en el mismo loop, así apagar el agente surte efecto ya."""
        import uvicorn

        from .web import crear_app

        config = uvicorn.Config(
            crear_app(),
            host=self._c.panel_host,
            port=self._c.panel_puerto,
            log_level="warning",
            access_log=False,
        )
        self._servidor_web = uvicorn.Server(config)
        asyncio.create_task(self._servidor_web.serve())
        log.info("Panel en http://%s:%s", self._c.panel_host, self._c.panel_puerto)

    def correr(self) -> None:
        log.info("Servicio LeadHunter arrancando")
        asyncio.run(self._correr())

    async def _correr(self) -> None:
        """Sostiene el loop mientras el bucle y el panel trabajan."""
        await self._al_arrancar()
        try:
            await asyncio.Event().wait()  # hasta Ctrl-C o hasta que launchd lo baje
        finally:
            await self._al_parar()
