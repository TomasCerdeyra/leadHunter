"""Configuración del proyecto, leída del .env y validada al arrancar.

Todo lo que sea secreto o dependa del entorno pasa por acá. Ningún módulo lee
os.environ directamente.
"""

from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

RAIZ = Path(__file__).resolve().parent.parent


class Proveedor(StrEnum):
    """De dónde salen los prospectos."""

    OVERPASS = "overpass"
    OVERTURE = "overture"
    GOOGLE = "google"


class Config(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=RAIZ / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Base de datos ---
    database_url: str

    # --- Prospección ---
    proveedor: Proveedor = Proveedor.GOOGLE
    google_maps_api_key: str = ""
    google_cuota_diaria: int = 200
    # Monthly cap for Places requests. Sweeps ask for the full Enterprise +
    # Atmosphere field set (phone and website alone are already Enterprise);
    # that SKU's free tier is 1,000 requests per month; 900 leaves a margin.
    google_cuota_mensual: int = 900

    # --- Panel web ---
    # 127.0.0.1 a propósito: escuchando ahí, sólo llega quien ya está adentro de
    # la Mac. Para verlo desde el celular hay que abrirlo (0.0.0.0), y entonces
    # deja de haber nada que lo proteja — por eso `panel_password` pasa a ser
    # obligatoria: el arranque se niega sin ella. Ver `web/seguridad.py`.
    panel_host: str = "127.0.0.1"
    panel_puerto: int = 8777
    panel_usuario: str = "admin"
    panel_password: str = ""

    # --- Ritmo del bucle de trabajo ---
    # El agente audita de corrido mientras haya cola. Estas pausas existen para
    # no clavar la máquina al 100%, no para racionar el trabajo.
    pausa_trabajando_seg: int = 5
    # Cuando no queda nada por auditar no tiene sentido volver a preguntar cada
    # 5 segundos: la cola sólo crece cuando el dueño larga un barrido.
    pausa_esperando_seg: int = 900
    # Apagado desde el panel: se chequea seguido para que prender el interruptor
    # tenga efecto casi inmediato y no haya que esperar 15 minutos.
    pausa_apagado_seg: int = 30
    # Tamaños de lote. Chicos a propósito: cada vuelta del bucle vuelve a mirar
    # si el agente sigue encendido, así apagarlo corta en segundos y no cuando
    # termina de procesar 250 leads.
    lote_auditoria: int = 40
    # Freno de mano: con la base a este porcentaje de los 500MB de Supabase, el
    # panel no larga barridos nuevos (ver `prospeccion/barrido.py`).
    freno_base_por_ciento: int = 90

    # --- Negocio ---
    # Desde dónde se ordena el catálogo de ciudades (`ciudades.py`): las
    # sugerencias del panel salen en círculos hacia afuera desde acá en vez de
    # por tamaño. Vacío = el orden por tamaño de ciudad.
    ciudad_base: str = ""
    pais: str = "AR"

    # Los ToS de Google Maps Platform prohíben cachear su contenido más de 30
    # días (el place_id es la excepción, ese se puede guardar para siempre).
    dias_retencion_datos_google: int = 30

    @field_validator("database_url")
    @classmethod
    def _driver_psycopg(cls, v: str) -> str:
        """SQLAlchemy necesita el driver explícito; Supabase da la URL sin él."""
        if v.startswith("postgresql://"):
            return v.replace("postgresql://", "postgresql+psycopg://", 1)
        return v

    @property
    def google_habilitado(self) -> bool:
        return bool(self.google_maps_api_key)


@lru_cache
def get_config() -> Config:
    try:
        return Config()  # type: ignore[call-arg]
    except ValidationError as error:
        # A new install without its `.env` lands here: say what to do instead
        # of showing pydantic's trace.
        if any(e["loc"] == ("database_url",) for e in error.errors()):
            raise SystemExit(
                "Falta DATABASE_URL. Copiá .env.example como .env y completalo "
                "(paso a paso en docs/instalacion.md)."
            ) from None
        raise
