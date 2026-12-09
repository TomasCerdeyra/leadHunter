"""Recompute diagnoses of leads already saved when a criterion changes.

New leads get the current criteria from the audit; these functions bring the
older ones up to date without a new sweep.
"""

import asyncio
from dataclasses import dataclass, field

from sqlalchemy import select

from .config import get_config
from .db import sesion
from .logging_setup import get_logger
from .models import Lead

log = get_logger(__name__)

# Small batches limit what is lost if the agent touches the base at the same time.
TANDA = 50

# --------------------------------------------------------------------------
# Rediagnóstico por redes verificadas
# --------------------------------------------------------------------------


@dataclass
class ResumenRediagnostico:
    revisados: int = 0
    pasaron_a_sin_web: int = 0
    siguen_solo_redes: int = 0

    def __str__(self) -> str:
        return (
            f"Revisados {self.revisados} leads SOLO_REDES: "
            f"{self.pasaron_a_sin_web} pasaron a SIN_WEB, "
            f"{self.siguen_solo_redes} tenían un perfil real."
        )


def rediagnosticar_solo_redes(dry_run: bool = False) -> ResumenRediagnostico:
    """Recalcula el diagnóstico de los SOLO_REDES con el criterio nuevo.

    Hasta ahora alcanzaba con que el proveedor trajera CUALQUIER red para
    marcar SOLO_REDES. Overture arrastra del feed de Meta un
    `facebook.com/<id numérico>` para casi cualquier local fichado, así que el
    82% del embudo terminó en el diagnóstico de mejor prioridad.

    No hace falta re-auditar nada: las redes ya están guardadas en
    `detalle_diagnostico`, sólo hay que volver a mirarlas con el criterio nuevo.
    """
    from .auditoria.auditor import redes_verificadas_de
    from .models import PRIORIDAD_DIAGNOSTICO, Diagnostico

    resumen = ResumenRediagnostico()

    with sesion() as s:
        leads = list(s.scalars(select(Lead).where(Lead.diagnostico == Diagnostico.SOLO_REDES)))
        for lead in leads:
            resumen.revisados += 1
            detalle = dict(lead.detalle_diagnostico or {})
            verificadas = redes_verificadas_de(detalle)

            if verificadas:
                resumen.siguen_solo_redes += 1
                if not dry_run:
                    detalle["redes_verificadas"] = verificadas
                    lead.detalle_diagnostico = detalle
                continue

            resumen.pasaron_a_sin_web += 1
            if dry_run:
                continue

            detalle["redes_verificadas"] = {}
            lead.detalle_diagnostico = detalle
            lead.diagnostico = Diagnostico.SIN_WEB
            # La prioridad se recalcula manteniendo el ajuste por teléfono que
            # ya tenía: la diferencia entre los dos diagnósticos es fija.
            lead.prioridad += (
                PRIORIDAD_DIAGNOSTICO[Diagnostico.SIN_WEB]
                - PRIORIDAD_DIAGNOSTICO[Diagnostico.SOLO_REDES]
            ) * 10

    log.info(str(resumen))
    return resumen


# --------------------------------------------------------------------------
# Rediagnóstico por antigüedad (Fase 5a)
# --------------------------------------------------------------------------


@dataclass
class ResumenWebVieja:
    revisados: int = 0
    marcados_web_vieja: int = 0
    siguen_web_ok: int = 0
    cambiaron_a_otra_cosa: int = 0
    errores: int = 0
    interrumpido: bool = False

    def __str__(self) -> str:
        final = " (interrumpido: lo que falta se retoma en la próxima corrida)"
        return (
            f"Revisados {self.revisados} leads con web sana: "
            f"{self.marcados_web_vieja} pasaron a WEB_VIEJA, "
            f"{self.siguen_web_ok} siguen WEB_OK, "
            f"{self.cambiaron_a_otra_cosa} hoy dan otro diagnóstico (se dejaron como estaban), "
            f"{self.errores} no se pudieron revisar" + (final if self.interrumpido else "")
        )


async def rediagnosticar_web_vieja(
    dry_run: bool = True,
    limite: int | None = None,
    concurrencia: int = 6,
) -> ResumenWebVieja:
    """Busca WEB_VIEJA entre los WEB_OK que ya están guardados.

    A diferencia de `rediagnosticar_solo_redes`, **esto sí vuelve a bajar el
    HTML de cada sitio**. Las señales de antigüedad (el año del footer, el meta
    generator, el jQuery, las tablas de maquetación) no se guardaron nunca:
    hasta esta fase el auditor ni siquiera las miraba, así que no hay nada en la
    base que volver a leer con otro criterio. Es la diferencia entre un
    recálculo de un segundo y una pasada de red sobre miles de dominios, y por
    eso acá hay concurrencia, tandas y la posibilidad de cortar a la mitad.

    Se puede interrumpir con Ctrl-C sin romper nada: cada tanda se graba en su
    propia transacción y los que ya cambiaron dejan de ser WEB_OK, así que la
    corrida siguiente arranca donde quedó esta en vez de repetir el trabajo.

    No se pausa el agente, a diferencia de `recuperar_emails`. Estos leads están
    en NO_VENDIBLE, que es un estado terminal: ninguna etapa del bucle de
    trabajo los toca, así que no hay carrera posible por la misma fila.
    """
    from .auditoria.auditor import Auditor
    from .models import PRIORIDAD_DIAGNOSTICO, Diagnostico, EstadoLead

    resumen = ResumenWebVieja()

    with sesion() as s:
        consulta = (
            select(Lead.id)
            .where(
                Lead.estado == EstadoLead.NO_VENDIBLE,
                Lead.diagnostico == Diagnostico.WEB_OK,
                Lead.sitio_web.is_not(None),
            )
            # Por id y no por prioridad: lo único que importa del orden es que
            # sea estable entre corridas, para que una interrumpida y la
            # siguiente no se pisen ni salteen a nadie.
            .order_by(Lead.id)
        )
        if limite:
            consulta = consulta.limit(limite)
        ids = list(s.scalars(consulta))

    if not ids:
        log.info("No hay leads WEB_OK con sitio para revisar")
        return resumen

    log.info(
        "Revisando la antigüedad de %d sitios (concurrencia %d, %s)",
        len(ids),
        concurrencia,
        "simulación" if dry_run else "aplicando",
    )
    auditor = Auditor(concurrencia=concurrencia, pais=get_config().pais)
    delta_prioridad = (
        PRIORIDAD_DIAGNOSTICO[Diagnostico.WEB_VIEJA] - PRIORIDAD_DIAGNOSTICO[Diagnostico.WEB_OK]
    ) * 10

    try:
        for i in range(0, len(ids), TANDA):
            tanda = ids[i : i + TANDA]
            with sesion() as s:
                trabajos = [
                    (
                        l.id,
                        l.sitio_web,
                        l.telefono_original,
                        (l.detalle_diagnostico or {}).get("redes", {}),
                    )
                    for l in (s.get(Lead, lead_id) for lead_id in tanda)
                    if l is not None and l.sitio_web
                ]

            try:
                resultados = await asyncio.gather(
                    *(auditor.auditar(web, tel, redes) for _, web, tel, redes in trabajos),
                    return_exceptions=True,
                )
            except asyncio.CancelledError:
                resumen.interrumpido = True
                break

            with sesion() as s:
                for (lead_id, _, _, _), resultado in zip(trabajos, resultados, strict=True):
                    resumen.revisados += 1
                    if isinstance(resultado, BaseException):
                        resumen.errores += 1
                        log.debug("Lead %d no se pudo revisar: %s", lead_id, resultado)
                        continue

                    if resultado.diagnostico is Diagnostico.WEB_OK:
                        resumen.siguen_web_ok += 1
                        continue

                    if resultado.diagnostico is not Diagnostico.WEB_VIEJA:
                        # El sitio cambió desde la auditoría original: se cayó,
                        # se le venció el certificado, se lo llevaron a un
                        # parking. Se cuenta y se informa, pero NO se toca:
                        # moverlo a un diagnóstico vendible implica meterlo de
                        # vuelta al pipeline con contacto y dedupe de teléfono,
                        # y eso es una re-auditoría completa, no un
                        # rediagnóstico. Este comando hace una sola cosa.
                        resumen.cambiaron_a_otra_cosa += 1
                        log.info(
                            "Lead %d hoy daría %s, no WEB_OK; se deja como está",
                            lead_id,
                            resultado.diagnostico.value,
                        )
                        continue

                    resumen.marcados_web_vieja += 1
                    if dry_run:
                        continue

                    lead = s.get(Lead, lead_id)
                    if lead is None:  # lo borró la purga de retención mientras tanto
                        continue
                    lead.diagnostico = Diagnostico.WEB_VIEJA
                    lead.detalle_diagnostico = {
                        **(lead.detalle_diagnostico or {}),
                        **resultado.detalle,
                        "redes": resultado.redes,
                        "redes_verificadas": resultado.redes_verificadas,
                    }
                    # Se mantiene el ajuste por teléfono que ya tenía la fila: la
                    # diferencia entre los dos diagnósticos es fija.
                    lead.prioridad += delta_prioridad
                    # El sitio acaba de contestar, así que la prueba de vida se
                    # refresca con la medición de ahora y no con la de hace meses.
                    lead.vitalidad = resultado.vitalidad
                    # El estado NO se toca. Sigue siendo NO_VENDIBLE hasta que
                    # exista un prompt que hable de remodelar; ver el comentario
                    # de `DIAGNOSTICOS_VENDIBLES` en `models.py`.

            log.info("%d/%d revisados", min(i + TANDA, len(ids)), len(ids))
    except (KeyboardInterrupt, asyncio.CancelledError):
        resumen.interrumpido = True
    finally:
        await auditor.cerrar()

    log.info(str(resumen))
    return resumen


# --------------------------------------------------------------------------
# Re-audit of saved websites
# --------------------------------------------------------------------------


@dataclass
class ResumenReauditoria:
    a_revisar: int = 0
    # "WEB_DEFICIENTE -> SIN_WEB": how many. Only the leads that changed.
    cambios: dict[str, int] = field(default_factory=dict)

    def __str__(self) -> str:
        if not self.cambios:
            return f"Leads con web a revisar: {self.a_revisar}. Ninguno cambió de diagnóstico."
        lineas = "\n".join(
            f"  {n:>4}  {cambio}" for cambio, n in sorted(self.cambios.items(), key=lambda c: -c[1])
        )
        return f"Leads con web revisados: {self.a_revisar}. Cambiaron:\n{lineas}"


async def reauditar_webs(dry_run: bool = True, concurrencia: int = 8) -> ResumenReauditoria:
    """Audit again every saved lead that has a website, with today's criteria.

    Unlike `rediagnosticar_web_vieja`, the lead goes through the whole audit
    again: it is put back in the audit queue and `auditar_pendientes` takes it
    like a new one. That is the only correct path when a lead may move between
    sellable and not sellable, because becoming a lead means getting its
    `Contacto` and its email, and leaving means not keeping them.

    Before going back to the queue, the lead keeps only what the provider
    gave: its email and the networks that did not come from the website. The
    rest was the old audit's reading of the page, and part of it is wrong by
    definition: the networks scraped from a directory listing are the
    directory's, not the business's.

    Stop the agent first: it audits the same queue.
    """
    from .auditoria.proceso import auditar_pendientes
    from .models import EstadoLead

    resumen = ResumenReauditoria()
    with sesion() as s:
        candidatos = s.scalars(
            select(Lead)
            .where(
                Lead.sitio_web.is_not(None),
                Lead.estado.in_(
                    [EstadoLead.AUDITADO, EstadoLead.NO_VENDIBLE, EstadoLead.ERROR_AUDITORIA]
                ),
            )
            .order_by(Lead.id)
        )
        # Filtered here and not in SQL: JSON queries differ between SQLite and
        # Postgres.
        elegidos = [l for l in candidatos if (l.detalle_diagnostico or {}).get("tiene_web")]
        resumen.a_revisar = len(elegidos)
        antes = {l.id: l.diagnostico.value if l.diagnostico else "-" for l in elegidos}
        if dry_run:
            return resumen

        for lead in elegidos:
            detalle = lead.detalle_diagnostico or {}
            de_la_web = set(detalle.get("redes_en_web") or [])
            limpio: dict = {
                "redes": {
                    red: url
                    for red, url in (detalle.get("redes") or {}).items()
                    if red not in de_la_web
                }
            }
            if detalle.get("email"):
                limpio["email"] = detalle["email"]
            lead.detalle_diagnostico = limpio
            lead.estado = EstadoLead.NUEVO
            lead.intentos_auditoria = 0
            lead.ultimo_error = None
            lead.contacto = None
            lead.contacto_email = None

    log.info("Volviendo a auditar %d leads con web", len(antes))
    while (await auditar_pendientes(limite=TANDA, concurrencia=concurrencia)).procesados:
        pass

    with sesion() as s:
        for lead_id, previo in antes.items():
            lead = s.get(Lead, lead_id)
            # A lead with no way to reach it is archived by the audit.
            despues = lead.diagnostico.value if lead and lead.diagnostico else "archivado"
            if despues != previo:
                cambio = f"{previo} -> {despues}"
                resumen.cambios[cambio] = resumen.cambios.get(cambio, 0) + 1
    return resumen
