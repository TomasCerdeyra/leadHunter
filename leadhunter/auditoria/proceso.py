"""Corre la auditoría sobre los leads pendientes y persiste el resultado."""

import asyncio
from dataclasses import dataclass

from sqlalchemy import or_, select

from .. import objetivos as objetivos_mod
from ..cadenas import detectar_cadenas
from ..db import archivar_lead, obtener_o_crear_contacto, obtener_o_crear_email, sesion
from ..logging_setup import get_logger
from ..models import (
    DIAGNOSTICOS_VENDIBLES,
    ESCALA_VITALIDAD,
    Diagnostico,
    EstadoLead,
    Lead,
    MotivoDescarte,
    Vitalidad,
)
from ..pais import pais_de_busqueda
from ..puntaje import puntaje_de_lead
from .auditor import Auditor

log = get_logger(__name__)


@dataclass
class ResumenAuditoria:
    procesados: int = 0
    vendibles: int = 0
    solo_email: int = 0  # vendibles a los que sólo se llega por mail
    # Vendibles sin teléfono ni mail, con un perfil verificable como única vía.
    solo_perfil: int = 0
    sin_contacto: int = 0
    web_ok_conservados: int = 0  # web sana: no se venden hoy, pero no se tiran
    # Web sana pero de hace una década. Se cuenta aparte del WEB_OK porque es el
    # tamaño del mercado del segundo producto.
    web_viejas: int = 0
    # Cadenas marcadas en esta vuelta. Siguen contando como vendibles: se quedan
    # en la base con `es_cadena=True` para poder filtrarlas.
    cadenas: int = 0
    errores: int = 0
    por_diagnostico: dict[str, int] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.por_diagnostico is None:
            self.por_diagnostico = {}

    def __str__(self) -> str:
        desglose = ", ".join(f"{k}={v}" for k, v in sorted(self.por_diagnostico.items()))
        return (
            f"Auditados {self.procesados}: {self.vendibles} vendibles "
            f"({self.solo_email} sólo por mail, {self.solo_perfil} sólo por perfil), "
            f"{self.sin_contacto} sin contacto, "
            f"{self.web_ok_conservados} con web OK (conservados), "
            f"{self.web_viejas} con web vieja (remodelación), "
            f"{self.cadenas} cadenas, {self.errores} errores"
            + (f" | {desglose}" if desglose else "")
        )


async def auditar_pendientes(limite: int = 50, concurrencia: int = 8) -> ResumenAuditoria:
    resumen = ResumenAuditoria()

    with sesion() as s:
        pendientes = list(
            s.scalars(
                select(Lead)
                .where(
                    or_(
                        Lead.estado == EstadoLead.NUEVO,
                        Lead.estado == EstadoLead.ERROR_AUDITORIA,
                    ),
                    Lead.intentos_auditoria < 3,
                )
                # Los que tienen Instagram se auditan primero.
                #
                # Medido sobre 13.359 lugares de La Plata: de los 960 con
                # Instagram, el 96,8% no tiene web propia; de los 12.123 que sólo
                # tienen un Facebook numérico, el 62,7%. O sea que el Instagram
                # predice fuertemente que el negocio va a calificar.
                #
                # Y va acá, en la cola de AUDITORÍA, que es la parte no obvia:
                # después de auditar ya sabemos con certeza
                # si tiene web o no, así que aguas abajo la señal es redundante
                # —el diagnóstico ya dice lo que el Instagram sugería—. Donde sí
                # rinde es decidiendo a quién mirar primero, porque adelanta a los
                # que más probablemente califiquen y con 334 días de cola
                # acumulada el orden de auditoría es lo que decide qué se ve.
                #
                # Ojo con lo que NO se hace acá: no se filtra ni se penaliza al
                # Facebook numérico. No hay evidencia de que sea peor lead (misma
                # confianza, 0,623 vs 0,619, y MÁS teléfono, 88,0% vs 86,7%) y es
                # el 91% de la base.
                .order_by(Lead.tiene_instagram.desc(), Lead.creado_en)
                .limit(limite)
            )
        )
        # Each business is read with its city's country (see `Auditor.auditar`).
        paises = objetivos_mod.paises()
        # Se saca lo necesario antes de soltar la sesión: la auditoría es lenta
        # y no conviene tener una conexión al pooler tomada mientras tanto.
        trabajos = [
            (
                l.id,
                l.sitio_web,
                l.telefono_original,
                (l.detalle_diagnostico or {}).get("redes", {}),
                paises.get(l.ciudad.strip().lower()),
            )
            for l in pendientes
        ]

    if not trabajos:
        log.info("No hay leads pendientes de auditoría")
        return resumen

    log.info("Auditando %d leads (concurrencia %d)", len(trabajos), concurrencia)
    auditor = Auditor(concurrencia=concurrencia, pais=pais_de_busqueda())
    try:
        resultados = await asyncio.gather(
            *(auditor.auditar(web, tel, redes, pais) for _, web, tel, redes, pais in trabajos),
            return_exceptions=True,
        )
    finally:
        await auditor.cerrar()

    with sesion() as s:
        for (lead_id, *_), resultado in zip(trabajos, resultados, strict=True):
            lead = s.get(Lead, lead_id)
            if lead is None:
                continue
            lead.intentos_auditoria += 1
            resumen.procesados += 1

            if isinstance(resultado, BaseException):
                lead.estado = EstadoLead.ERROR_AUDITORIA
                lead.ultimo_error = f"{type(resultado).__name__}: {resultado}"[:500]
                resumen.errores += 1
                continue

            lead.diagnostico = resultado.diagnostico
            # MERGE, no reemplazo. La prospección deja acá el email que trae el
            # proveedor, y la auditoría no lo conoce: pisar el diccionario
            # entero borraba el email de TODOS los leads antes de llegar a
            # guardarlo, tres líneas más abajo. Resultado: 0 emails en la base
            # con el 63% de los negocios teniendo uno.
            lead.detalle_diagnostico = {
                **(lead.detalle_diagnostico or {}),
                **resultado.detalle,
                "redes": resultado.redes,
                # Las que prueban que el negocio armó algo (ver
                # `urls.perfil_verificable`). Separadas de `redes` porque `redes`
                # sigue sirviendo para depurar de dónde salió el diagnóstico.
                "redes_verificadas": resultado.redes_verificadas,
            }
            lead.prioridad = resultado.prioridad
            # Prueba de que el negocio existe, en su propia columna. Ver
            # `ResultadoAuditoria.vitalidad`.
            # The better of what Google said and what the website shows, on
            # `ESCALA_VITALIDAD`. A business Google reports closed stays closed:
            # a website that answers does not reopen the shop.
            if lead.vitalidad is not Vitalidad.GOOGLE_CERRADO and ESCALA_VITALIDAD.index(
                resultado.vitalidad
            ) > ESCALA_VITALIDAD.index(lead.vitalidad or Vitalidad.DESCONOCIDA):
                lead.vitalidad = resultado.vitalidad
            lead.ultimo_error = resultado.error
            resumen.por_diagnostico[resultado.diagnostico.value] = (
                resumen.por_diagnostico.get(resultado.diagnostico.value, 0) + 1
            )

            if resultado.diagnostico not in DIAGNOSTICOS_VENDIBLES:
                # Tiene una web que anda bien: no hay nada que venderle HOY.
                #
                # Antes se archivaba en `vistos`, que guarda seis campos
                # (fuente, place_id, motivo, rubro, ciudad, fecha) y borra
                # nombre, teléfono, dirección, sitio web y el detalle del
                # diagnóstico. Eso destruía dos cosas: el mercado del producto de
                # remodelación de web vieja, y el único segmento del embudo con
                # prueba positiva de que el negocio existe — el servidor
                # contestó, alguien paga el hosting.
                #
                # Ahora se queda en `leads` con todos sus datos y en un estado
                # terminal, así que ninguna etapa lo toca. No se le crea
                # `Contacto` ni `ContactoEmail`: el teléfono queda igual en
                # `telefono_original` y en el detalle del diagnóstico.
                #
                # El WEB_VIEJA cae en la misma rama: es el mercado de otro
                # producto (remodelación) y los datos quedan todos guardados,
                # incluidas las señales que dispararon el diagnóstico.
                lead.estado = EstadoLead.NO_VENDIBLE
                if resultado.diagnostico is Diagnostico.WEB_VIEJA:
                    resumen.web_viejas += 1
                else:
                    resumen.web_ok_conservados += 1
                continue

            # El email se guarda ANTES de cualquier descarte. Iba después del
            # corte por "sin teléfono", así que el negocio al que sólo se puede
            # llegar por mail se archivaba en `vistos` — que no guarda emails —
            # y la dirección se perdía para siempre.
            # The provider's address wins; otherwise the one the website
            # publishes (`Auditor` stores it as `email_web`).
            detalle_lead = lead.detalle_diagnostico or {}
            if correo := detalle_lead.get("email"):
                lead.contacto_email = obtener_o_crear_email(s, correo, "proveedor")
            elif correo := detalle_lead.get("email_web"):
                lead.contacto_email = obtener_o_crear_email(s, correo, "web")

            if resultado.telefono_e164 is None:
                if lead.contacto_email is None and not resultado.redes_verificadas:
                    # Ni teléfono, ni mail, ni un perfil verificable: no hay
                    # ningún dato para llegarle al negocio.
                    archivar_lead(s, lead, MotivoDescarte.SIN_CONTACTO)
                    resumen.sin_contacto += 1
                    continue
                # Sin teléfono pero con mail o con un perfil verificable sigue
                # siendo un lead: se llega por ahí.
                lead.estado = EstadoLead.AUDITADO
                resumen.vendibles += 1
                if lead.contacto_email is not None:
                    resumen.solo_email += 1
                else:
                    resumen.solo_perfil += 1
                continue

            # Un número compartido por varios locales no descarta a ninguno: los
            # leads quedan todos y apuntan al mismo `Contacto`.
            lead.contacto = obtener_o_crear_contacto(
                s,
                resultado.telefono_e164,
                resultado.telefono_es_movil,
                resultado.origen_telefono,
            )
            lead.estado = EstadoLead.AUDITADO
            resumen.vendibles += 1

        # The score depends on what the audit just found (diagnosis, phone,
        # vitality), so it is recomputed for every lead still in the base.
        s.flush()
        for lead_id, *_ in trabajos:
            if (lead := s.get(Lead, lead_id)) is not None:
                lead.puntaje_ficha = puntaje_de_lead(lead)

        # Después de auditar, con los nombres nuevos ya en la base, se recalculan
        # las cadenas: la tercera sucursal de algo puede haber llegado recién
        # ahora. Es sólo una marca (`es_cadena`): el lead se queda en la base.
        resumen.cadenas = detectar_cadenas(s)

    log.info(str(resumen))
    return resumen
