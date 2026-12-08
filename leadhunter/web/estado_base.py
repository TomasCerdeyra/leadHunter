"""El único lugar por donde el panel toca la base, y el que sabe decir "está caída".

El panel mostraba tres cosas distintas de la misma forma —la pantalla en
blanco—: que la base no responde, que la base respondió y no hay nada cargado,
y que el código se rompió. El día que Supabase pausó el proyecto por
inactividad, los seis endpoints contestaron 500 y el dueño no tenía cómo saber
cuál de las tres era.

Acá vive la primera. `base()` envuelve `sesion()` y traduce "no llegué a la
base" a `BaseCaida`. Lo que la base contesta —cero filas incluido— pasa
derecho: una base vacía es un estado normal del sistema y cada tarjeta del
panel lo cuenta con su propio texto.

Cubre el bloque entero y no sólo la sesión que abre: adentro de `with base():`
se pueden llamar funciones que abren su propia sesión (`agente_encendido`,
`tablero`, `informe_ciudad`) y el error sale igual de clasificado.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.exc import ArgumentError, DBAPIError, DisconnectionError, NoSuchModuleError
from sqlalchemy.orm import Session

from ..db import sesion
from ..logging_setup import get_logger

log = get_logger(__name__)

# Qué hacer, en el orden en que conviene mirarlo. Va al navegador y se muestra
# tal cual: un cartel que dice "error de conexión" y nada más deja al dueño en
# el mismo lugar que la pantalla en blanco.
QUE_HACER = [
    "Entrá a supabase.com y fijate que el proyecto no esté pausado. En el plan "
    "free se pausa solo después de una semana sin uso y el host deja de existir.",
    "Revisá DATABASE_URL en el .env. Tiene que ser la del pooler "
    "(…pooler.supabase.com): la directa sólo resuelve por IPv6 y desde una "
    "conexión hogareña argentina no anda.",
    "Si recién restauraste el proyecto, esperá un par de minutos y recargá: el "
    "host tarda en volver a resolver.",
]

# El mensaje de una URL mal escrita la incluye entera, contraseña adentro, y
# este texto se le manda al navegador. Se tapa antes de que salga del proceso.
_CREDENCIALES = re.compile(r"://[^/\s]*:[^/\s@]*@")


class BaseCaida(RuntimeError):
    """No se pudo llegar a la base.

    Distinto de "la base contestó y no hay nada": eso no es un error, es el
    estado normal de un sistema recién instalado.
    """

    def __init__(self, causa: Exception) -> None:
        # `orig` es el error del driver ("FATAL: tenant/user ... not found"),
        # sin el SQL ni los parámetros que SQLAlchemy le cuelga al suyo. Es la
        # única línea que le sirve a alguien para saber qué pasó.
        crudo = str(getattr(causa, "orig", None) or causa).strip()
        self.detalle = _CREDENCIALES.sub("://***:***@", crudo.splitlines()[0])[:200]
        super().__init__(self.detalle)


def _no_responde(e: Exception) -> bool:
    """¿Es "no llegué a la base" o "la consulta está mal"?

    `statement is None` significa que el error pasó abriendo la conexión y no
    corriendo una consulta: DNS que no resuelve, proyecto pausado, contraseña
    cambiada. `connection_invalidated` es la otra mitad: la conexión se murió
    en el medio, que es lo que hace el pooler de Supabase con las ociosas.

    Un error CON `statement` no entra: "no such column" es un bug nuestro y
    tiene que seguir siendo un 500 ruidoso. Taparlo con un cartel amable que
    dice "revisá Supabase" manda al dueño a buscar el problema al lugar
    equivocado, que es exactamente lo que se está arreglando acá.
    """
    if isinstance(e, DBAPIError):
        return e.statement is None or bool(e.connection_invalidated)
    # URL mal escrita o driver que falta: nunca hubo una base a la que llegar.
    return isinstance(e, ArgumentError | NoSuchModuleError | DisconnectionError)


@contextmanager
def base() -> Iterator[Session]:
    """`sesion()`, pero traduciendo "la base no responde" a `BaseCaida`."""
    try:
        with sesion() as s:
            yield s
    except BaseCaida:
        raise
    except Exception as e:
        if not _no_responde(e):
            raise
        caida = BaseCaida(e)
        # A nivel warning y no error: el proceso está sano, lo que se cayó es
        # algo de afuera. En el log importa que quede la causa, porque el
        # navegador se queda con una línea sola.
        log.warning("La base no responde: %s", caida.detalle)
        raise caida from e


def como_dict(e: BaseCaida) -> dict:
    """El cuerpo que ve el navegador. Mismo formato en los 503 y en el resumen."""
    return {
        "disponible": False,
        "error": "base_caida",
        "titulo": "No me puedo conectar a la base de datos",
        "detalle": e.detalle,
        "que_hacer": QUE_HACER,
    }
