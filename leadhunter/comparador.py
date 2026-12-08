"""Compara la cobertura de datos de contacto entre proveedores.

Existe para responder con datos una pregunta que cuesta plata: ¿vale la pena
poner la tarjeta en Google Cloud, o alcanza con OpenStreetMap?

Corre el mismo rubro y la misma ciudad por los dos lados y compara lo único que
importa: **cuántos de los negocios encontrados se pueden efectivamente contactar**.
Un proveedor que devuelve 500 negocios sin teléfono vale menos que uno que
devuelve 80 con WhatsApp.

Gasta pocas requests a propósito (`presupuesto`), para que la respuesta salga
casi gratis del free tier.
"""

from dataclasses import dataclass

from .logging_setup import get_logger
from .prospeccion.base import NegocioCrudo, Zona
from .prospeccion.geo import geocodificar
from .prospeccion.rubros import buscar_rubro

log = get_logger(__name__)


@dataclass
class Cobertura:
    proveedor: str
    total: int = 0
    con_telefono: int = 0
    con_movil: int = 0
    con_web: int = 0
    con_redes: int = 0
    contactables: int = 0
    requests: int = 0
    error: str | None = None

    @property
    def porcentaje_contactable(self) -> float:
        return (self.contactables / self.total * 100) if self.total else 0.0

    @property
    def porcentaje_movil(self) -> float:
        return (self.con_movil / self.total * 100) if self.total else 0.0


def _medir(proveedor: str, negocios: list[NegocioCrudo], pais: str) -> Cobertura:
    from .auditoria.telefono import normalizar_telefono

    c = Cobertura(proveedor=proveedor, total=len(negocios))
    for n in negocios:
        if n.telefono:
            c.con_telefono += 1
            if (norm := normalizar_telefono(n.telefono, pais)) and norm[1]:
                c.con_movil += 1
        if n.sitio_web:
            c.con_web += 1
        if n.redes:
            c.con_redes += 1
        if n.tiene_algo_de_contacto:
            c.contactables += 1
    return c


async def comparar(
    rubro_clave: str,
    ciudad: str,
    pais: str = "AR",
    presupuesto_google: int = 12,
) -> list[Cobertura]:
    """Devuelve la cobertura de cada proveedor disponible para ese rubro y ciudad."""
    from .config import get_config
    from .prospeccion.overpass import ProveedorOverpass

    rubro = buscar_rubro(rubro_clave)
    zona: Zona = await geocodificar(ciudad, pais)
    resultados: list[Cobertura] = []

    # --- Proveedores gratuitos ---
    from .prospeccion.overture import ProveedorOverture

    for constructor in (ProveedorOverpass, ProveedorOverture):
        prov = constructor()
        try:
            negocios = await prov.buscar(rubro, zona)
            resultados.append(_medir(prov.nombre, negocios, pais))
        except Exception as e:  # noqa: BLE001
            resultados.append(Cobertura(proveedor=constructor.nombre, error=str(e)[:150]))
        finally:
            await prov.cerrar()

    # --- Google ---
    if not get_config().google_habilitado:
        resultados.append(
            Cobertura(
                proveedor="google",
                error="sin GOOGLE_MAPS_API_KEY en el .env — no se puede comparar",
            )
        )
        return resultados

    from .prospeccion.google_places import ProveedorGooglePlaces

    google = ProveedorGooglePlaces(limite_requests=presupuesto_google)
    try:
        negocios = await google.buscar(rubro, zona)
        cobertura = _medir("google", negocios, pais)
        cobertura.requests = google._requests_hechas
        resultados.append(cobertura)
    except Exception as e:  # noqa: BLE001
        resultados.append(Cobertura(proveedor="google", error=str(e)[:150]))
    finally:
        await google.cerrar()

    return resultados
