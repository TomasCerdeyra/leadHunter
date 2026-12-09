"""Orquesta una corrida de prospección: geocodifica, busca y persiste sin duplicar."""

from dataclasses import dataclass, field

from sqlalchemy import select

from ..config import Proveedor as ProveedorConfig
from ..config import get_config
from ..db import sesion
from ..emails import es_email_util, normalizar_email
from ..logging_setup import get_logger
from ..models import ESCALA_VITALIDAD, Fuente, Lead, Resena, Visto, Vitalidad, ahora
from ..pais import pais_de_busqueda
from ..puntaje import calcular_puntaje, puntaje_de_lead
from .base import NegocioCrudo, Proveedor, Zona
from .clasificador import clasificar, es_lead
from .geo import geocodificar
from .rubros import Rubro, buscar_rubro

log = get_logger(__name__)


@dataclass
class ResultadoProspeccion:
    rubro: str
    ciudad: str
    proveedor: str
    encontrados: int = 0
    nuevos: int = 0
    ya_estaban: int = 0
    sin_contacto_util: int = 0
    descartados_por_categoria: int = 0
    # Cuántos leads nuevos por rubro. Barriendo, es el dato que dice qué
    # tiene la ciudad; con rubro fijo tiene una sola clave.
    por_rubro: dict[str, int] = field(default_factory=dict)
    # Where a sweep cut by the budget or the quota stopped; None if it finished.
    avance: dict | None = None
    # Rubros completed by this run, grid size and requests spent. Only Google
    # fills them; see `Proveedor` in base.py.
    rubros_terminados: list[str] = field(default_factory=list)
    celdas: int | None = None
    requests: int = 0
    corte: str | None = None
    # Zone sweep: cells not searched yet ([] = done); None for other sweeps.
    zona_pendiente: list[list[float]] | None = None

    def __str__(self) -> str:
        return (
            f"{self.rubro} en {self.ciudad} vía {self.proveedor}: "
            f"{self.encontrados} encontrados, {self.nuevos} nuevos, "
            f"{self.ya_estaban} ya estaban, {self.sin_contacto_util} sin contacto útil"
            + (
                f", {self.descartados_por_categoria} de rubros que no compran"
                if self.descartados_por_categoria
                else ""
            )
            + (f" | {len(self.por_rubro)} rubros distintos" if len(self.por_rubro) > 1 else "")
            + (" | barrido a medias, se puede retomar" if self.avance else "")
        )


def crear_proveedor(
    cual: ProveedorConfig | str | None = None, limite_requests: int | None = None
) -> Proveedor:
    """Fábrica. Es el único lugar del proyecto que sabe qué proveedores existen.

    `limite_requests` is the per-run budget; only Google spends requests.
    """
    cual = cual or get_config().proveedor
    match ProveedorConfig(cual):
        case ProveedorConfig.OVERPASS:
            from .overpass import ProveedorOverpass

            return ProveedorOverpass()
        case ProveedorConfig.OVERTURE:
            from .overture import ProveedorOverture

            return ProveedorOverture()
        case ProveedorConfig.GOOGLE:
            from .google_places import ProveedorGooglePlaces

            return ProveedorGooglePlaces(limite_requests=limite_requests)
    raise ValueError(f"Proveedor desconocido: {cual}")


async def barrer_zona(
    ciudad: str,
    proveedor: Proveedor | None = None,
    dry_run: bool = False,
    rubros: list[str] | None = None,
    progreso: dict | None = None,
    informar=None,
    zona: Zona | None = None,
) -> ResultadoProspeccion:
    """Barre una ciudad entera. El rubro se asigna clasificando la categoría.

    Ver `clasificador.py` para las mediciones que llevaron a esto: con Overture,
    buscar rubro por rubro veía el 38% de los negocios vendibles. Con Google,
    `rubros` limita el barrido a esos rubros (None = el catálogo) y `progreso`
    dice qué ya está hecho; ver `prospeccion/barrido.py`.
    """
    return await prospectar(
        None,
        ciudad,
        proveedor=proveedor,
        dry_run=dry_run,
        rubros=rubros,
        progreso=progreso,
        informar=informar,
        zona=zona,
    )


async def prospectar(
    rubro: str | Rubro | None,
    ciudad: str,
    proveedor: Proveedor | None = None,
    dry_run: bool = False,
    rubros: list[str] | None = None,
    progreso: dict | None = None,
    informar=None,
    zona: Zona | None = None,
) -> ResultadoProspeccion:
    """Busca en una ciudad y guarda los que no teníamos.

    Con `rubro=None` barre la zona entera y a cada negocio le asigna el rubro
    según su categoría. Con un rubro puntual se comporta como antes, que sirve
    para probar algo suelto desde la terminal.
    """
    rubro_obj = buscar_rubro(rubro) if isinstance(rubro, str) else rubro
    propio = proveedor is None
    proveedor = proveedor or crear_proveedor()

    resultado = ResultadoProspeccion(
        rubro=rubro_obj.clave if rubro_obj else "(barrido)",
        ciudad=ciudad,
        proveedor=proveedor.nombre,
    )

    try:
        # `zona` is the place already fixed for the city (see
        # `objetivos.zona_de`); without one, the name is looked up.
        if zona is None:
            zona = await geocodificar(ciudad, pais_de_busqueda())
        if rubros is not None:
            proveedor.rubros_a_barrer = rubros
        if progreso is not None:
            proveedor.progreso = progreso
        if informar is not None:
            proveedor.informar = informar
        negocios = await proveedor.buscar(rubro_obj, zona)
        # Providers that cannot resume (Overture, Overpass) always finish.
        resultado.avance = getattr(proveedor, "avance_pendiente", None)
        resultado.rubros_terminados = list(getattr(proveedor, "rubros_terminados", []))
        resultado.celdas = getattr(proveedor, "celdas_total", None)
        resultado.requests = getattr(proveedor, "requests_hechas", 0)
        resultado.corte = getattr(proveedor, "corte", None)
        resultado.zona_pendiente = getattr(proveedor, "zona_pendiente", None)
    finally:
        if propio:
            await proveedor.cerrar()

    # Un mismo negocio puede venir repetido dentro de la misma corrida.
    unicos: dict[str, NegocioCrudo] = {n.place_id: n for n in negocios}
    resultado.encontrados = len(unicos)

    if dry_run:
        log.info("[dry-run] %d negocios encontrados, no se guarda nada", len(unicos))
        for n in list(unicos.values())[:10]:
            log.info(
                "  %s | tel=%s | web=%s | redes=%s",
                n.nombre[:40],
                n.telefono or "-",
                n.sitio_web or "-",
                ",".join(n.redes) or "-",
            )
        return resultado

    fuente = Fuente(proveedor.nombre)
    with sesion() as s:
        # Dos queries en vez de N: los que ya son leads y los que ya descartamos.
        # Sin lo segundo, cada corrida reprocesaría los descartados para siempre.
        leads_existentes = {
            lead.place_id: lead
            for lead in s.scalars(
                select(Lead).where(Lead.fuente == fuente, Lead.place_id.in_(unicos.keys()))
            )
        }
        existentes = set(leads_existentes) | set(
            s.scalars(
                select(Visto.place_id).where(
                    Visto.fuente == fuente, Visto.place_id.in_(unicos.keys())
                )
            )
        )

        for place_id, n in unicos.items():
            if place_id in existentes:
                resultado.ya_estaban += 1
                if place_id in leads_existentes and n.ficha is not None:
                    # Google already billed this answer: keep it fresh.
                    _refrescar(leads_existentes[place_id], n)
                continue

            if not n.tiene_algo_de_contacto:
                # Sin teléfono, sin web y sin redes no hay por dónde agarrarlo.
                resultado.sin_contacto_util += 1
                continue

            # Con rubro fijo manda el rubro; barriendo, el que trajo el proveedor
            # (Google busca rubro por rubro) y si no, lo dice la categoría.
            clave_rubro = rubro_obj.clave if rubro_obj else (n.rubro or clasificar(n.categoria))
            if rubro_obj is None and not es_lead(n.categoria):
                # Red de seguridad: la consulta ya filtra la lista negra, pero
                # los otros proveedores no la aplican.
                resultado.descartados_por_categoria += 1
                continue
            resultado.por_rubro[clave_rubro] = resultado.por_rubro.get(clave_rubro, 0) + 1

            lead = Lead(
                fuente=fuente,
                place_id=place_id,
                nombre=n.nombre,
                direccion=n.direccion,
                telefono_original=n.telefono,
                sitio_web=n.sitio_web,
                rubro=clave_rubro,
                ciudad=ciudad,
                lat=n.lat,
                lon=n.lon,
                # Las redes que ya nos dio el proveedor se guardan para que la
                # auditoría no tenga que redescubrirlas.
                detalle_diagnostico=_detalle_inicial(n),
                confianza=n.confianza,
                fuente_actualizada_en=n.fuente_actualizada_en,
                puntaje_ficha=calcular_puntaje(
                    tiene_web=bool(n.sitio_web),
                    telefono="otro" if n.telefono else None,
                    tiene_email=bool(n.email),
                    tiene_instagram="instagram" in n.redes,
                    vitalidad=n.vitalidad,
                    cantidad_resenas=(n.ficha or {}).get("cantidad_resenas"),
                ),
                # Tener Instagram predice fuertemente que el negocio no tiene
                # web propia, que es el criterio de calificación del producto.
                # Medido sobre 13.359 lugares de La Plata: de los 960 con
                # Instagram, el 96,8% no tiene web propia, contra el 62,7% de
                # los 12.123 que sólo tienen un Facebook numérico.
                tiene_instagram="instagram" in n.redes,
                vitalidad=n.vitalidad or Vitalidad.DESCONOCIDA,
            )
            _aplicar_ficha(lead, n)
            s.add(lead)
            resultado.nuevos += 1

    log.info(str(resultado))
    return resultado


def _aplicar_ficha(lead: Lead, n: NegocioCrudo) -> None:
    """Writes Google's full place card (columns and reviews) onto the lead.

    The one place that writes those columns, for new leads and re-sweeps alike.
    Providers other than Google bring no card and the lead is left untouched.
    """
    if n.ficha is None:
        return
    for columna, valor in n.ficha.items():
        setattr(lead, columna, valor)
    # delete-orphan removes the previous reviews.
    lead.resenas = [Resena(**r) for r in (n.resenas or [])]


def _refrescar(lead: Lead, n: NegocioCrudo) -> None:
    """A re-sweep found a place that is already a lead: refresh Google's data.

    Name and address are Google's and are refreshed. Phone and website are only
    restored when they were emptied: the audit worked on the values
    the lead has, and they are not changed under its feet.
    """
    lead.nombre = n.nombre
    lead.direccion = n.direccion
    if lead.telefono_original is None:
        lead.telefono_original = n.telefono
    if lead.sitio_web is None:
        lead.sitio_web = n.sitio_web
    _aplicar_ficha(lead, n)
    if n.vitalidad is not None:
        # Google's answer is renewed (a review may now be over a year old, the
        # shop may have closed); what the audit proved on the website is kept
        # when it is better, as the audit itself does.
        web = lead.vitalidad in (Vitalidad.WEB_RESPONDE, Vitalidad.WHATSAPP_PUBLICADO)
        if (
            n.vitalidad is Vitalidad.GOOGLE_CERRADO
            or not web
            or ESCALA_VITALIDAD.index(n.vitalidad) > ESCALA_VITALIDAD.index(lead.vitalidad)
        ):
            lead.vitalidad = n.vitalidad
    lead.puntaje_ficha = puntaje_de_lead(lead)
    lead.datos_refrescados_en = ahora()


def _detalle_inicial(n: NegocioCrudo) -> dict | None:
    """Lo que el proveedor ya nos dio y la auditoría no tiene que redescubrir."""
    detalle: dict = {}
    if n.redes:
        detalle["redes"] = n.redes
    email = normalizar_email(n.email)
    if email and es_email_util(email):
        detalle["email"] = email
    return detalle or None
