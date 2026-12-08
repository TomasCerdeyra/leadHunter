"""Los comandos que se corren a mano, desde el panel.

**Qué entra acá y qué no.** Sólo los comandos de una vez: los que se corren
cuando hace falta, terminan y no vuelven. La auditoría (`auditar`, `ciclo`) NO
tiene botón: el bucle continuo ya la hace sola. Buscar negocios con Google tiene
su propia sección, «Barrido» (ver `web/barrido.py`), que reusa `Corridas`.

**Por qué en segundo plano.** `purgar` y los dos `rediagnosticar` tardan minutos:
sostener el request esos minutos deja al navegador con la rueda girando, se come
un worker y se corta solo con cualquier proxy en el medio. La acción se larga en
un hilo aparte y la página pregunta cómo viene.

**Por qué UNA por vez.** Dos `rediagnosticar` simultáneos escriben el mismo
diagnóstico del mismo lead desde dos transacciones; dos `comparar` gastan
requests de Google al doble sin que nadie lo haya pedido. El candado es de verdad
(compare-and-swap bajo lock), no un botón deshabilitado en la pantalla: la
pantalla se puede tener abierta en dos pestañas.

**Por qué no se reusa `ACTIVIDAD`.** El registro de actividad del bucle
(`leadhunter/actividad.py`) tiene exactamente la forma que hace falta y se reusa
**la clase**. Lo que no se puede compartir es la instancia: una acción manual no
para el bucle, así que los dos estarían escribiendo "qué estoy haciendo" en el
mismo lugar y cada uno taparía al otro. En Inicio se vería "Purgando la base"
cuando lo que el agente está haciendo es auditar.
"""

import asyncio
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from ..actividad import Actividad
from ..config import get_config
from ..logging_setup import get_logger

log = get_logger(__name__)


# --------------------------------------------------------------------------
# Lo que una acción recibe y lo que devuelve
# --------------------------------------------------------------------------


@dataclass
class Resultado:
    """Lo que se ve cuando la acción termina.

    Con `titulo` sólo alcanzaría para decir "listo", que es justamente lo que no
    sirve: la pregunta que uno se hace después de correr algo es *qué pasó*. Por
    eso el resumen viaja entero, y las acciones que devuelven una lista
    (`censo`, `salud`) traen su tabla.
    """

    titulo: str
    detalle: list[str] = field(default_factory=list)
    columnas: tuple[str, ...] = ()
    filas: list[list[str]] = field(default_factory=list)
    nota: str = ""

    def como_dict(self) -> dict:
        return {
            "titulo": self.titulo,
            "detalle": self.detalle,
            "columnas": list(self.columnas),
            "filas": self.filas,
            "nota": self.nota,
        }


@dataclass
class Contexto:
    """Lo que la acción necesita saber: con qué parámetros y si es simulacro."""

    parametros: dict
    simulacro: bool
    progreso: Callable[[str], None]

    def texto(self, clave: str, por_defecto: str = "") -> str:
        return str(self.parametros.get(clave) or por_defecto).strip()

    def numero(self, clave: str, por_defecto: int) -> int:
        try:
            return int(self.parametros.get(clave))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return por_defecto


@dataclass(frozen=True)
class Campo:
    """Un parámetro que la acción pide antes de correr."""

    clave: str
    etiqueta: str
    tipo: str = "texto"  # texto | numero
    por_defecto: str = ""
    ayuda: str = ""
    # De dónde saca el desplegable la pantalla. Lo resuelve `app.py`, que es
    # quien tiene a mano los objetivos y el catálogo de rubros.
    fuente: str = ""


@dataclass(frozen=True)
class Accion:
    """Un comando con nombre de persona y con las consecuencias escritas.

    `nombre` y `que_hace` no son adorno: el pedido era que se sepa qué se puede
    hacer con sólo mirar la pantalla, y "rediagnosticar-web-vieja" no le dice
    nada a nadie. `escribe` es lo que separa mirar de tocar, que es la única
    distinción que importa antes de apretar.
    """

    clave: str
    nombre: str
    que_hace: str
    consecuencia: str
    correr: Callable[[Contexto], Awaitable[Resultado]]
    escribe: bool = False
    simulacro: bool = False
    necesita_base: bool = True
    campos: tuple[Campo, ...] = ()
    # Por qué no se puede correr ahora (p. ej. falta la API key). Devuelve None
    # si está todo. Se evalúa contra la config, sin
    # tocar la base: es lo que permite que el botón salga deshabilitado CON el
    # motivo en vez de fallar al tocarlo.
    requisito: Callable[[], str | None] | None = None
    # Lo que gasta, con el número. Recibe la sesión abierta cuando hay base.
    costo: Callable[[Session | None], str] | None = None
    # Cuánto tarda, en criollo. Es lo que decide si uno la larga ahora o después.
    tarda: str = "segundos"


# --------------------------------------------------------------------------
# La corrida en curso
# --------------------------------------------------------------------------


class Corridas:
    """El candado de una-por-vez y el estado de la que está corriendo.

    `_actividad` es la misma clase que usa el bucle: qué se está haciendo, desde
    cuándo, y qué fue lo último. Lo que se agrega alrededor es lo que el bucle no
    necesita — si fue simulacro, el resultado completo y el error.
    """

    def __init__(self) -> None:
        self._candado = threading.Lock()
        self._actividad = Actividad()
        self._clave: str | None = None
        self._simulacro = True
        self._resultado: Resultado | None = None
        self._error: str | None = None

    @property
    def ocupado(self) -> bool:
        return self._actividad.ocupado

    def largar(self, accion: Accion, ctx: Contexto) -> bool:
        """Arranca la acción en un hilo. False si ya hay otra corriendo.

        El chequeo y la marca van bajo el mismo lock a propósito: preguntar
        primero y marcar después deja la ventana en la que dos pedidos casi
        simultáneos pasan los dos, que es exactamente el caso que esto evita.
        """
        with self._candado:
            if self._actividad.ocupado:
                return False
            self._clave = accion.clave
            self._simulacro = ctx.simulacro
            self._resultado = None
            self._error = None
            self._actividad.empezar(accion.nombre, "simulacro" if ctx.simulacro else "en serio")

        hilo = threading.Thread(
            target=self._correr,
            args=(accion, ctx),
            name=f"accion-{accion.clave}",
            daemon=True,
        )
        hilo.start()
        return True

    def _correr(self, accion: Accion, ctx: Contexto) -> None:
        """El hilo. Con su propio event loop: acá no se le pide nada al del panel.

        `asyncio.run` y no `run_coroutine_threadsafe` contra el loop del
        servicio: en ese loop viven el bucle y este mismo panel, y una acción que
        se pasa dos minutos bajando HTML los congelaría a los dos.
        """
        try:
            resultado = asyncio.run(accion.correr(ctx))
        except Exception as e:  # noqa: BLE001 - el error es el resultado que hay que mostrar
            log.exception("Falló la acción %s", accion.clave)
            self._error = f"{type(e).__name__}: {e}"[:400]
            self._actividad.terminar(self._error)
            return
        self._resultado = resultado
        self._actividad.terminar(resultado.titulo)

    def progreso(self, texto: str) -> None:
        """Lo que la acción cuenta mientras trabaja. Sin esto, `purgar` son dos
        minutos de una barra que no dice nada."""
        if self._actividad.ocupado:
            self._actividad.detalle = texto

    def como_dict(self) -> dict:
        a = self._actividad.como_dict()
        return {
            "corriendo": a["ocupado"],
            "clave": self._clave,
            "nombre": a["tarea"] or a["ultima_tarea"],
            "detalle": a["detalle"],
            "simulacro": self._simulacro,
            "segundos": a["segundos"],
            "termino_en": a["ultima_vez"],
            "resultado": self._resultado.como_dict() if self._resultado else None,
            "error": self._error,
        }


CORRIDAS = Corridas()


# --------------------------------------------------------------------------
# Las acciones
# --------------------------------------------------------------------------


async def _purgar(ctx: Contexto) -> Resultado:
    from ..retencion import compactar_descartados, purgar_datos_vencidos

    dias = ctx.numero("dias_gracia", 7)
    ctx.progreso("buscando datos de Google vencidos")
    n = purgar_datos_vencidos(dry_run=ctx.simulacro)
    ctx.progreso("compactando los descartados")
    m = compactar_descartados(dias, dry_run=ctx.simulacro)

    verbo = "se purgarían" if ctx.simulacro else "purgados"
    return Resultado(
        f"{n + m} filas: {n} {verbo} por retención de Google y {m} descartados compactados.",
        detalle=[
            f"{n} leads de Google con más de 30 días pierden nombre, dirección, "
            "teléfono y sitio (lo exigen sus términos).",
            f"{m} descartados hace más de {dias} días quedan en esqueleto.",
        ],
        nota="El place_id se conserva siempre: ningún negocio se vuelve a procesar de cero."
        + (" Esto fue un simulacro: no se tocó nada." if ctx.simulacro else ""),
    )


async def _rediagnosticar(ctx: Contexto) -> Resultado:
    from ..reparar import rediagnosticar_solo_redes

    ctx.progreso("revisando los SOLO_REDES uno por uno")
    resumen = rediagnosticar_solo_redes(dry_run=ctx.simulacro)
    return Resultado(
        str(resumen),
        nota="Esto fue un simulacro: no se tocó ningún diagnóstico." if ctx.simulacro else "",
    )


async def _rediagnosticar_web_vieja(ctx: Contexto) -> Resultado:
    from ..reparar import rediagnosticar_web_vieja

    limite = ctx.numero("limite", 200)
    ctx.progreso(f"bajando el HTML de hasta {limite or 'todos los'} sitios")
    resumen = await rediagnosticar_web_vieja(
        dry_run=ctx.simulacro, limite=limite or None, concurrencia=6
    )
    return Resultado(
        str(resumen),
        nota="Esto fue un simulacro: no se tocó ningún diagnóstico."
        if ctx.simulacro
        else "Los WEB_VIEJA siguen en NO_VENDIBLE: son el mercado de remodelación, "
        "no el de hacer una web de cero.",
    )


async def _comparar(ctx: Contexto) -> Resultado:
    from ..comparador import comparar

    rubro, ciudad = ctx.texto("rubro"), ctx.texto("ciudad")
    if not rubro or not ciudad:
        raise ValueError("Faltan el rubro y la ciudad")
    presupuesto = ctx.numero("presupuesto", 12)

    ctx.progreso(f"preguntándole a cada proveedor por {rubro} en {ciudad}")
    coberturas = await comparar(rubro, ciudad, get_config().pais, presupuesto)

    filas = []
    for c in coberturas:
        if c.error:
            filas.append([c.proveedor, c.error, "", "", "", ""])
            continue
        filas.append(
            [
                c.proveedor,
                str(c.total),
                str(c.con_telefono),
                f"{c.con_movil} ({c.porcentaje_movil:.0f}%)",
                f"{c.contactables} ({c.porcentaje_contactable:.0f}%)",
                str(c.requests or "—"),
            ]
        )

    validos = sorted((c for c in coberturas if not c.error), key=lambda c: -c.contactables)
    titulo = (
        f"{validos[0].proveedor} es el que más contactables trae: {validos[0].contactables}."
        if validos
        else "Ningún proveedor devolvió datos comparables."
    )
    return Resultado(
        titulo,
        columnas=("Proveedor", "Negocios", "Con tel.", "Celulares", "Contactables", "Requests"),
        filas=filas,
        nota="No se guardó nada en la base: esto es una medición.",
    )


async def _censo(ctx: Contexto) -> Resultado:
    from sqlalchemy import select

    from ..db import sesion
    from ..models import Lead

    ciudad, calle = ctx.texto("ciudad"), ctx.texto("calle")
    if not ciudad:
        raise ValueError("Falta la ciudad")

    with sesion() as s:
        q = select(Lead).where(Lead.ciudad == ciudad)
        if calle:
            q = q.where(Lead.direccion.ilike(f"%{calle}%"))
        leads = list(s.scalars(q.order_by(Lead.direccion, Lead.nombre)))

    if not leads:
        return Resultado(f"No hay nada en la base para {ciudad!r}.")

    # Se corta la tabla: una ciudad grande son miles de filas y el navegador las
    # dibuja todas. Para salir a caminar se usa una avenida por vez, no la ciudad
    # entera; el filtro por calle es el que hace esto usable.
    TOPE = 300
    filas = [
        [l.nombre or "—", l.direccion or "—", l.rubro, str(l.diagnostico or "sin auditar")]
        for l in leads[:TOPE]
    ]
    sobran = len(leads) - len(filas)
    return Resultado(
        f"{len(leads)} negocios en {ciudad}" + (f", calle {calle!r}" if calle else "") + ".",
        columnas=("Nombre", "Dirección", "Rubro", "Diagnóstico"),
        filas=filas,
        nota=(
            f"Se muestran los primeros {TOPE}; filtrá por calle para ver el resto. "
            if sobran
            else ""
        )
        + "Los que veas caminando y no estén acá son el agujero de cobertura.",
    )


async def _salud(ctx: Contexto) -> Resultado:
    from sqlalchemy import func, select, text

    from ..db import sesion
    from ..models import Lead, Visto

    LIMITE_MB = 500  # plan free de Supabase

    with sesion() as s:
        n_leads = s.scalar(select(func.count(Lead.id))) or 0
        n_vistos = s.scalar(select(func.count(Visto.id))) or 0
        try:
            tablas = s.execute(
                text(
                    """SELECT relname, pg_size_pretty(pg_total_relation_size(c.oid)) AS lindo
                       FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE n.nspname = 'public' AND relkind = 'r'
                       ORDER BY pg_total_relation_size(c.oid) DESC"""
                )
            ).all()
            total_mb = float(
                s.execute(text("SELECT pg_database_size(current_database())/1048576.0")).scalar()
                or 0
            )
        except Exception:  # noqa: BLE001 - motor sin esas funciones (SQLite en los tests)
            tablas, total_mb = [], 0.0

    procesados = n_leads + n_vistos
    if total_mb <= 0:
        return Resultado(
            f"{procesados} negocios procesados ({n_leads} leads y {n_vistos} descartados).",
            nota="Este motor no sabe decir cuánto pesa la base; el detalle por tabla es de Postgres.",
        )

    conteos = {"leads": n_leads, "vistos": n_vistos}
    pct = total_mb / LIMITE_MB * 100
    # Se descuenta el piso de ~10MB de Postgres vacío: sin eso, con pocos datos
    # la proyección sale disparatada.
    por_negocio = max(total_mb - 10, 0.1) / procesados if procesados else 0
    capacidad = int((LIMITE_MB - 10) / por_negocio) if por_negocio else 0

    return Resultado(
        f"{total_mb:.0f} MB de {LIMITE_MB} ({pct:.0f}% del plan free de Supabase).",
        detalle=[
            f"{procesados} negocios procesados. A este ritmo entran ~{capacidad:,} "
            "antes de llegar al límite.".replace(",", ".")
        ]
        if capacidad
        else [],
        columnas=("Tabla", "Tamaño", "Filas"),
        filas=[[nombre, lindo, str(conteos.get(nombre, ""))] for nombre, lindo in tablas],
    )


# --------------------------------------------------------------------------
# El catálogo
# --------------------------------------------------------------------------


def _falta_google() -> str | None:
    if get_config().google_habilitado:
        return None
    return "Falta GOOGLE_MAPS_API_KEY en el .env: sin key no hay a quién preguntarle."


def _costo_comparar(s: Session | None) -> str:
    return "Gasta requests de Google: las que digas de presupuesto, y ni una más."


ACCIONES: dict[str, Accion] = {
    a.clave: a
    for a in [
        Accion(
            clave="purgar",
            nombre="Liberar espacio en la base",
            que_hace="Borra los datos de Google que pasaron los 30 días y deja en "
            "esqueleto a los descartados viejos.",
            consecuencia="No se pierde ningún negocio: el place_id queda siempre, así "
            "que ninguno se vuelve a procesar de cero. Sí se pierden nombre, dirección "
            "y teléfono de los que ya estaban descartados.",
            correr=_purgar,
            escribe=True,
            simulacro=True,
            tarda="hasta un par de minutos",
            campos=(
                Campo(
                    "dias_gracia",
                    "Días de gracia",
                    "numero",
                    "7",
                    "Cuánto se conserva un descartado entero antes de vaciarlo.",
                ),
            ),
        ),
        Accion(
            clave="rediagnosticar",
            nombre="Recalcular los «sólo redes»",
            que_hace="Vuelve a mirar los leads marcados SOLO_REDES con el criterio "
            "nuevo: un Facebook numérico que nadie verificó ya no cuenta como red.",
            consecuencia="Los que no tenían un perfil de verdad pasan a SIN_WEB.",
            correr=_rediagnosticar,
            escribe=True,
            simulacro=True,
            tarda="un par de minutos",
        ),
        Accion(
            clave="rediagnosticar-web-vieja",
            nombre="Buscar webs viejas entre las que dimos por buenas",
            que_hace="Vuelve a bajar el HTML de cada lead con web sana y busca señales "
            "de que la página es de hace diez años.",
            consecuencia="Los que dan viejo pasan a WEB_VIEJA y quedan en la base como "
            "NO_VENDIBLE: son el mercado de remodelación.",
            correr=_rediagnosticar_web_vieja,
            escribe=True,
            simulacro=True,
            tarda="minutos, y usa red: baja un sitio por lead",
            campos=(Campo("limite", "Cuántos sitios revisar", "numero", "200", "0 = todos."),),
        ),
        Accion(
            clave="comparar",
            nombre="Probar qué proveedor trae más negocios",
            que_hace="Busca lo mismo en cada proveedor y cuenta cuántos negocios "
            "CONTACTABLES devuelve cada uno.",
            consecuencia="No guarda nada: es una medición para decidir con qué "
            "proveedor conviene barrer.",
            correr=_comparar,
            escribe=False,
            requisito=_falta_google,
            costo=_costo_comparar,
            tarda="menos de un minuto",
            campos=(
                Campo("rubro", "Rubro", "texto", "", "Del catálogo del agente.", fuente="rubros"),
                Campo(
                    "ciudad",
                    "Ciudad",
                    "texto",
                    "",
                    "Como figura en los objetivos.",
                    fuente="ciudades",
                ),
                Campo(
                    "presupuesto",
                    "Tope de requests a Google",
                    "numero",
                    "12",
                    "Es el gasto máximo de esta prueba.",
                ),
            ),
        ),
        Accion(
            clave="censo",
            nombre="La lista de una ciudad para salir a caminar",
            que_hace="Todo lo que la base tiene de una ciudad, ordenado por dirección.",
            consecuencia="No toca nada. Sirve para medir el agujero de cobertura: los "
            "negocios que ves caminando y no están en la lista no están en ningún dataset.",
            correr=_censo,
            escribe=False,
            tarda="segundos",
            campos=(
                Campo(
                    "ciudad",
                    "Ciudad",
                    "texto",
                    "",
                    "Como figura en los objetivos.",
                    fuente="ciudades",
                ),
                Campo(
                    "calle",
                    "Filtrar por calle",
                    "texto",
                    "",
                    "Un pedazo de la dirección. Conviene: una ciudad entera no se camina.",
                ),
            ),
        ),
        Accion(
            clave="salud",
            nombre="Cuánto pesa la base",
            que_hace="El tamaño de cada tabla y cuánto margen queda del plan free de Supabase.",
            consecuencia="No toca nada. Es el número que dice cuándo hay que purgar: el "
            "plan free son 500 MB y el agente deja de prospectar antes de llenarlo.",
            correr=_salud,
            escribe=False,
            tarda="segundos",
        ),
    ]
}


# --------------------------------------------------------------------------
# Lo que NO tiene botón, y por qué
# --------------------------------------------------------------------------

# Que la pantalla lo diga es la mitad del asunto: sin esto, el dueño se queda
# preguntándose si se olvidaron de poner el botón o si hay un motivo.

LO_HACE_EL_BUCLE = [
    {
        "comando": "leadhunter auditar",
        "nombre": "Revisar sus webs",
        "por_que": "El bucle audita todo lo que encuentra, sin parar, mientras haya cola.",
    },
    {
        "comando": "leadhunter ciclo",
        "nombre": "Una vuelta completa",
        "por_que": "Es una vuelta de auditoría, lo que el bucle hace de corrido. "
        "Correrlo aparte le pelea la conexión a Supabase al agente que ya está trabajando.",
    },
]

SOLO_TERMINAL = [
    {
        "comando": "leadhunter servicio",
        "nombre": "Arrancar el agente",
        "por_que": "Es el proceso que sostiene todo, este panel incluido. Si lo estás "
        "viendo, ya está corriendo.",
    },
    {
        "comando": "leadhunter panel",
        "nombre": "Arrancar sólo el panel",
        "por_que": "Es esta pantalla.",
    },
    {
        "comando": "leadhunter ubicar-ciudades",
        "nombre": "Geocodificar el catálogo de ciudades",
        "por_que": "Se corre una sola vez y deja las coordenadas en un archivo. "
        "No hay nada que decidir.",
    },
]

EN_OTRA_PAGINA = [
    {"comando": "leadhunter informe", "nombre": "El informe de brecha digital", "donde": "informe"},
    {"comando": "leadhunter exportar", "nombre": "Bajar el dataset", "donde": "leads"},
    {"comando": "leadhunter leads", "nombre": "Ver los leads", "donde": "leads"},
    {"comando": "leadhunter ver", "nombre": "La ficha de un lead", "donde": "leads"},
    {"comando": "leadhunter rendimiento", "nombre": "Qué rubro rinde", "donde": "rendimiento"},
    {"comando": "leadhunter estado", "nombre": "El embudo", "donde": "inicio"},
    {
        "comando": "leadhunter prospectar",
        "nombre": "Buscar negocios en una ciudad",
        "donde": "barrido",
    },
    {"comando": "leadhunter objetivos", "nombre": "Las ciudades barridas", "donde": "barrido"},
    {"comando": "leadhunter config", "nombre": "Cómo está armado", "donde": "configuracion"},
    {"comando": "leadhunter rubros", "nombre": "Los rubros del catálogo", "donde": "configuracion"},
]
