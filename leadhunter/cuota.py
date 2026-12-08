"""Cortafuegos de cuota para las APIs que cobran.

Cuenta cada request a Google Places en la tabla `uso_api`, con un tope diario y
otro mensual. El mensual existe porque teléfono y web caen en el SKU Enterprise,
que tiene 1.000 requests gratis por mes: pasado eso, cada 1.000 se pagan.
"""

from datetime import date

from sqlalchemy import func, select

from .db import consumo_hoy, registrar_uso, sesion
from .logging_setup import get_logger
from .models import UsoApi

log = get_logger(__name__)


class CuotaAgotada(RuntimeError):
    """Se llegó a un tope de requests (corrida, día o mes). Corta la corrida, no es un error."""


def consumo_del_mes(proveedor: str, hoy: date | None = None) -> int:
    """Requests de `proveedor` en el mes calendario de `hoy`."""
    # `fecha` is stored as YYYY-MM-DD, so the month is a string prefix.
    prefijo = (hoy or date.today()).strftime("%Y-%m-")
    with sesion() as s:
        total = s.scalar(
            select(func.coalesce(func.sum(UsoApi.requests), 0)).where(
                UsoApi.proveedor == proveedor, UsoApi.fecha.like(f"{prefijo}%")
            )
        )
    return int(total or 0)


class ControlDeCuota:
    """Un contador diario por proveedor, con tope duro diario y, opcional, mensual.

    El tope mensual sale de los términos de Google: los campos que usamos caen en
    el SKU Enterprise, que trae 1.000 requests gratis por mes.

    `limite_corrida` es un segundo techo, en memoria y por instancia, para poder
    probar sin miedo: `comparar` lo usa para gastar diez requests y no doscientos.
    """

    def __init__(
        self,
        proveedor: str,
        cuota_diaria: int,
        limite_corrida: int | None = None,
        variable_env: str = "",
        cuota_mensual: int | None = None,
        variable_env_mensual: str = "",
    ) -> None:
        self.proveedor = proveedor
        self.cuota_diaria = cuota_diaria
        self.cuota_mensual = cuota_mensual
        self.variable_env_mensual = variable_env_mensual
        self.limite_corrida = limite_corrida
        self.variable_env = variable_env
        self.requests_hechas = 0

    def verificar(self) -> int:
        """Devuelve el consumo de hoy, o levanta `CuotaAgotada`."""
        if self.limite_corrida is not None and self.requests_hechas >= self.limite_corrida:
            raise CuotaAgotada(
                f"Alcanzado el tope de esta corrida ({self.limite_corrida} requests)."
            )
        with sesion() as s:
            usados = consumo_hoy(s, self.proveedor)
        if usados >= self.cuota_diaria:
            sugerencia = f" o subí {self.variable_env}" if self.variable_env else ""
            raise CuotaAgotada(
                f"Cuota diaria de {self.proveedor} agotada ({usados}/{self.cuota_diaria}). "
                f"Se retoma mañana{sugerencia}."
            )
        if self.cuota_mensual is not None:
            del_mes = consumo_del_mes(self.proveedor)
            if del_mes >= self.cuota_mensual:
                sugerencia = (
                    f" o subí {self.variable_env_mensual}" if self.variable_env_mensual else ""
                )
                raise CuotaAgotada(
                    f"Cuota mensual de {self.proveedor} agotada "
                    f"({del_mes}/{self.cuota_mensual}). Se retoma el mes que viene{sugerencia}."
                )
        return usados

    def contar(self, cantidad: int = 1) -> None:
        self.requests_hechas += cantidad
        with sesion() as s:
            registrar_uso(s, self.proveedor, cantidad)
