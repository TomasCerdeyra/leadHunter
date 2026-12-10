"""Conexión a la base y helpers de acceso.

Notas sobre Supabase: la connection string es la del *pooler* (pgbouncer), no la
directa — la directa sólo resuelve por IPv6 y desde una conexión hogareña
argentina normalmente no anda. Como el pooler corta conexiones ociosas, va
`pool_pre_ping` sí o sí; sin eso, el orquestador corriendo 24/7 se muere con
"server closed the connection unexpectedly" en la primera query después de un
rato de inactividad.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session, sessionmaker

from .config import get_config
from .logging_setup import get_logger
from .models import (
    Ajuste,
    Base,
    Contacto,
    ContactoEmail,
    Lead,
    MotivoDescarte,
    UsoApi,
    Visto,
)

log = get_logger(__name__)

_engine = None
_Sesion: sessionmaker[Session] | None = None


def get_engine():
    global _engine
    if _engine is None:
        c = get_config()
        if c.database_url.startswith("sqlite"):
            _engine = _engine_sqlite(c.database_url)
        else:
            _engine = create_engine(
                c.database_url,
                pool_pre_ping=True,  # el pooler cierra conexiones ociosas
                pool_recycle=300,
                pool_size=5,
                max_overflow=2,
                connect_args={"connect_timeout": 15},
            )
    return _engine


def _engine_sqlite(url: str):
    """The local base: one file, several threads writing to it.

    SQLite takes one writer at a time. Three settings make the others wait
    their turn instead of failing with "database is locked":

    - WAL: readers do not block the writer, nor the writer the readers.
    - busy_timeout: a writer that finds the base taken waits up to 30 s.
    - BEGIN IMMEDIATE: a transaction takes the write turn when it starts. A
      plain BEGIN takes it at the first write, and two transactions that read
      first and then both write deadlock: SQLite fails one of them at once,
      without waiting, whatever the timeout.
    """
    engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

    @event.listens_for(engine, "connect")
    def _al_conectar(conexion, _registro) -> None:
        # Let SQLAlchemy open the transactions, so `_al_empezar` decides how.
        conexion.isolation_level = None
        cursor = conexion.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    @event.listens_for(engine, "begin")
    def _al_empezar(conexion) -> None:
        conexion.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def get_sessionmaker() -> sessionmaker[Session]:
    global _Sesion
    if _Sesion is None:
        _Sesion = sessionmaker(bind=get_engine(), expire_on_commit=False)
    return _Sesion


@contextmanager
def sesion() -> Iterator[Session]:
    """Sesión con commit al salir bien y rollback si algo explota."""
    s = get_sessionmaker()()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def crear_tablas() -> None:
    Base.metadata.create_all(get_engine())
    log.info("Tablas creadas/verificadas")


def preparar_base() -> None:
    """Brings the database to the latest schema: creates it on a new install.

    Runs the Alembic migrations, so it does nothing on a base already up to
    date. The Alembic config is built in code, without `alembic.ini`, because
    loading that file reconfigures logging and silences the app's loggers.
    """
    from alembic import command
    from alembic.config import Config as ConfigAlembic

    from .config import RAIZ

    config = ConfigAlembic()
    config.set_main_option("script_location", str(RAIZ / "migrations"))
    command.upgrade(config, "head")
    log.info("Base de datos al día")


# --------------------------------------------------------------------------
# Dedupe
# --------------------------------------------------------------------------


def obtener_o_crear_contacto(
    s: Session, telefono_e164: str, es_movil: bool, origen: str
) -> Contacto:
    """Un número = una fila. Si ya existe, se devuelve el existente.

    Acá es donde se evita escribirle 5 veces al dueño de una cadena con 5
    sucursales: los 5 leads apuntan al mismo Contacto.
    """
    contacto = s.scalar(select(Contacto).where(Contacto.telefono_e164 == telefono_e164))
    if contacto is not None:
        return contacto

    contacto = Contacto(telefono_e164=telefono_e164, es_movil=es_movil, origen=origen)
    s.add(contacto)
    s.flush()
    return contacto


def obtener_o_crear_email(s: Session, email: str, origen: str) -> ContactoEmail:
    """Una dirección = una fila, igual que con los teléfonos."""
    contacto = s.scalar(select(ContactoEmail).where(ContactoEmail.email == email))
    if contacto is not None:
        return contacto
    contacto = ContactoEmail(email=email, origen=origen)
    s.add(contacto)
    s.flush()
    return contacto


def ya_procesado(s: Session, fuente: str, place_id: str) -> bool:
    """True si este negocio ya lo miramos, sea lead o descarte.

    Consulta las DOS tablas. Si sólo mirara `leads`, los descartados volverían a
    entrar al pipeline en cada corrida y se les volvería a auditar el sitio.
    """
    es_lead = s.scalar(
        select(Lead.id).where(Lead.fuente == fuente, Lead.place_id == place_id).limit(1)
    )
    if es_lead is not None:
        return True
    return (
        s.scalar(
            select(Visto.id).where(Visto.fuente == fuente, Visto.place_id == place_id).limit(1)
        )
        is not None
    )


def lead_existe(s: Session, fuente: str, place_id: str) -> bool:
    """Sólo mira `leads`. Para el filtro de prospección usá `ya_procesado`."""
    return (
        s.scalar(select(Lead.id).where(Lead.fuente == fuente, Lead.place_id == place_id).limit(1))
        is not None
    )


def archivar_lead(s: Session, lead: Lead, motivo: MotivoDescarte) -> Visto:
    """Saca el lead de `leads` y deja constancia en `vistos`.

    El contacto NO se toca: otros leads pueden compartir el mismo número.
    """
    visto = s.scalar(
        select(Visto).where(Visto.fuente == lead.fuente, Visto.place_id == lead.place_id)
    )
    if visto is None:
        visto = Visto(
            fuente=lead.fuente,
            place_id=lead.place_id,
            motivo=motivo,
            rubro=lead.rubro,
            ciudad=lead.ciudad,
        )
        s.add(visto)
    else:
        visto.motivo = motivo
    s.delete(lead)
    s.flush()
    return visto


# --------------------------------------------------------------------------
# Cuota de API
# --------------------------------------------------------------------------


def consumo_hoy(s: Session, proveedor: str) -> int:
    hoy = date.today().isoformat()
    fila = s.scalar(select(UsoApi).where(UsoApi.fecha == hoy, UsoApi.proveedor == proveedor))
    return fila.requests if fila else 0


def registrar_uso(s: Session, proveedor: str, cantidad: int = 1) -> int:
    """Suma requests al contador del día. Devuelve el total acumulado."""
    hoy = date.today().isoformat()
    fila = s.scalar(select(UsoApi).where(UsoApi.fecha == hoy, UsoApi.proveedor == proveedor))
    if fila is None:
        fila = UsoApi(fecha=hoy, proveedor=proveedor, requests=0)
        s.add(fila)
    fila.requests += cantidad
    s.flush()
    return fila.requests


# --------------------------------------------------------------------------
# Ajustes en caliente
# --------------------------------------------------------------------------

AGENTE_ACTIVO = "agente_activo"

# Las etapas del bucle que se pueden frenar sueltas, sin apagar el agente entero.
# Una etapa guardada que ya no existe (p. ej. la vieja "redaccion") se ignora al
# leer: ver `pausas_desde_texto`.
ETAPAS_EN_PAUSA = "etapas_en_pausa"
ETAPAS_DEL_BUCLE = ("prospeccion", "auditoria")


def get_ajuste(clave: str, por_defecto: str = "") -> str:
    with sesion() as s:
        fila = s.get(Ajuste, clave)
        return fila.valor if fila else por_defecto


def set_ajuste(clave: str, valor: str) -> None:
    with sesion() as s:
        fila = s.get(Ajuste, clave)
        if fila is None:
            s.add(Ajuste(clave=clave, valor=valor))
        else:
            fila.valor = valor


def agente_encendido() -> bool:
    """Por defecto encendido: si nunca se tocó el interruptor, el agente trabaja."""
    return get_ajuste(AGENTE_ACTIVO, "true") == "true"


def encender_agente(encendido: bool) -> None:
    set_ajuste(AGENTE_ACTIVO, "true" if encendido else "false")
    log.info("Agente %s desde el panel", "encendido" if encendido else "apagado")


def pausas_desde_texto(crudo: str) -> set[str]:
    """Del texto guardado a etapas conocidas. Lo que no se reconoce se ignora."""
    return {e.strip() for e in crudo.split(",") if e.strip() in ETAPAS_DEL_BUCLE}


def etapas_en_pausa() -> set[str]:
    return pausas_desde_texto(get_ajuste(ETAPAS_EN_PAUSA))


def pausar_etapa(etapa: str, pausada: bool) -> set[str]:
    """Frena o suelta una etapa del bucle. Devuelve cómo quedaron todas.

    Va a la tabla `ajustes` y no a una variable del proceso a propósito: el
    servicio se reinicia (el sistema lo relanza, un deploy, un Ctrl-C), y una
    pausa que se olvida al reiniciar es peor que no tenerla — el dueño cree que
    la etapa está frenada y en realidad volvió a correr sola.
    """
    if etapa not in ETAPAS_DEL_BUCLE:
        raise ValueError(f"{etapa!r} no es una etapa del bucle")
    quedan = etapas_en_pausa()
    quedan.add(etapa) if pausada else quedan.discard(etapa)
    set_ajuste(ETAPAS_EN_PAUSA, ",".join(sorted(quedan)))
    log.info("Etapa %s %s desde el panel", etapa, "pausada" if pausada else "reanudada")
    return quedan


def interruptores() -> tuple[bool, set[str]]:
    """El interruptor general y las etapas pausadas, en un solo viaje a la base.

    El bucle pregunta las dos cosas en CADA vuelta, y desde Argentina cada ida y
    vuelta al pooler de Supabase son ~300ms. Dos `get_ajuste` sueltos serían
    medio segundo por vuelta pagado para leer dos filas de la misma tabla.
    """
    with sesion() as s:
        filas = {
            a.clave: a.valor
            for a in s.scalars(
                select(Ajuste).where(Ajuste.clave.in_([AGENTE_ACTIVO, ETAPAS_EN_PAUSA]))
            )
        }
    # Sin fila = encendido, igual que `agente_encendido`: si nunca se tocó el
    # interruptor, el agente trabaja.
    return filas.get(AGENTE_ACTIVO, "true") == "true", pausas_desde_texto(
        filas.get(ETAPAS_EN_PAUSA, "")
    )


def tamanio_base_mb(s: Session) -> float:
    """Cuánto pesa la base, o 0 si el motor no sabe decirlo.

    `pg_database_size` es de Postgres; los tests corren contra SQLite y no la
    tienen. Devolver 0 en vez de explotar es a propósito: esto es un número
    informativo y un guardarraíl, nada que justifique tirar abajo una corrida.
    """
    try:
        return float(
            s.execute(text("SELECT pg_database_size(current_database())/1048576.0")).scalar() or 0
        )
    except Exception:  # noqa: BLE001 - motor sin esa función
        return 0.0
