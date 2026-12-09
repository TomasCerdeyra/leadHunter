"""Cortafuegos de cuota para las APIs que cobran.

Cuenta cada request a Google Places en la tabla `uso_api`, con un tope diario y
otro mensual. El mensual existe porque teléfono y web caen en el SKU Enterprise,
que tiene 1.000 requests gratis por mes: pasado eso, cada 1.000 se pagan.
"""

from datetime import date

from sqlalchemy import func, select

from .config import get_config
from .db import consumo_hoy, get_ajuste, registrar_uso, sesion
from .logging_setup import get_logger
from .models import Ajuste, UsoApi

log = get_logger(__name__)

# Google's free tier for the SKU the sweeps use (phone and website are
# Enterprise fields): 1,000 requests a month. Past that, every request is billed.
GRATIS_POR_MES = 1000
# A ceiling against typos: 100000 instead of 1000 is a four-figure bill.
TOPE_MAXIMO = 100_000

# The caps set from the panel live in `ajustes` and win over the `.env`: the
# owner changes them without touching a file or restarting the service.
AJUSTE_DIARIO = "google_cuota_diaria"
AJUSTE_MENSUAL = "google_cuota_mensual"


def _entero(crudo: str, por_defecto: int) -> int:
    try:
        valor = int(crudo)
    except ValueError:
        return por_defecto
    return valor if valor > 0 else por_defecto


def topes_google() -> tuple[int, int]:
    """(daily, monthly) caps in force: the panel's if set, else the `.env`'s."""
    c = get_config()
    diario = _entero(get_ajuste(AJUSTE_DIARIO), c.google_cuota_diaria)
    mensual = _entero(get_ajuste(AJUSTE_MENSUAL), c.google_cuota_mensual)
    # The API validates before saving; these limits also hold for a value
    # written straight into the base. The `.env` values are taken as they are.
    if hay_topes_propios():
        mensual = min(mensual, TOPE_MAXIMO)
        diario = min(diario, mensual)
    return diario, mensual


def hay_topes_propios() -> bool:
    return bool(get_ajuste(AJUSTE_DIARIO) or get_ajuste(AJUSTE_MENSUAL))


def guardar_topes_google(diario: int, mensual: int, acepto_cobro: bool = False) -> None:
    """Saves both caps, or raises `ValueError` with a message for the owner.

    Nothing is saved unless both are valid, and a monthly cap above the free
    tier needs `acepto_cobro`: it is the line between free and paid.
    """
    if diario < 1 or mensual < 1:
        raise ValueError("Los topes tienen que ser números mayores que cero.")
    if diario > mensual:
        raise ValueError("El tope por día no puede ser mayor que el del mes.")
    if mensual > TOPE_MAXIMO:
        raise ValueError(f"El tope máximo es {TOPE_MAXIMO:,} pedidos por mes.".replace(",", "."))
    if mensual > GRATIS_POR_MES and not acepto_cobro:
        raise ValueError(
            "Google da 1.000 pedidos gratis por mes; pasado eso, cada pedido se cobra "
            "en tu cuenta de Google. Confirmá que lo aceptás para guardar un tope de "
            f"{mensual} por mes."
        )
    with sesion() as s:
        for clave, valor in ((AJUSTE_DIARIO, diario), (AJUSTE_MENSUAL, mensual)):
            fila = s.get(Ajuste, clave)
            if fila is None:
                s.add(Ajuste(clave=clave, valor=str(valor)))
            else:
                fila.valor = str(valor)
    log.info("Topes de Google desde el panel: %d por día, %d por mes", diario, mensual)


def borrar_topes_google() -> None:
    """Back to the `.env` caps."""
    with sesion() as s:
        for clave in (AJUSTE_DIARIO, AJUSTE_MENSUAL):
            if (fila := s.get(Ajuste, clave)) is not None:
                s.delete(fila)
    log.info("Topes de Google: vuelven a los del .env")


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
