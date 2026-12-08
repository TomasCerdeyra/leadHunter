"""Qué está haciendo el agente en este momento.

El panel decía "trabajando" y nada más, que en la práctica no informa nada: el
ciclo corre cada 6 horas, así que el 99% del tiempo el agente está esperando, y
"trabajando" hacía pensar que estaba buscando en ese instante.

Acá se lleva registro de la última acción y de si hay algo corriendo ahora, para
poder mostrar la diferencia entre "prendido" y "haciendo algo".

Vive en memoria del proceso a propósito: es información de la corrida actual, no
historia que valga la pena guardar en la base.
"""

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime


@dataclass
class Actividad:
    """Estado en vivo del agente."""

    tarea: str | None = None  # qué está haciendo AHORA, o None si espera
    detalle: str = ""
    desde: datetime | None = None

    ultima_tarea: str | None = None
    ultimo_detalle: str = ""
    ultima_vez: datetime | None = None
    ultimo_resultado: str = ""

    _candado: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def empezar(self, tarea: str, detalle: str = "") -> None:
        with self._candado:
            self.tarea = tarea
            self.detalle = detalle
            self.desde = datetime.now(UTC)

    def terminar(self, resultado: str = "") -> None:
        with self._candado:
            self.ultima_tarea = self.tarea
            self.ultimo_detalle = self.detalle
            self.ultima_vez = datetime.now(UTC)
            self.ultimo_resultado = resultado
            self.tarea = None
            self.detalle = ""
            self.desde = None

    @property
    def ocupado(self) -> bool:
        return self.tarea is not None

    def segundos_corriendo(self) -> float | None:
        if self.desde is None:
            return None
        return (datetime.now(UTC) - self.desde).total_seconds()

    def como_dict(self) -> dict:
        return {
            "ocupado": self.ocupado,
            "tarea": self.tarea,
            "detalle": self.detalle,
            "segundos": round(self.segundos_corriendo() or 0),
            "ultima_tarea": self.ultima_tarea,
            "ultimo_detalle": self.ultimo_detalle,
            "ultimo_resultado": self.ultimo_resultado,
            "ultima_vez": self.ultima_vez.isoformat() if self.ultima_vez else None,
        }


# Una sola instancia para todo el proceso: el bot, el scheduler y el panel viven
# en el mismo, así que todos ven lo mismo.
ACTIVIDAD = Actividad()
