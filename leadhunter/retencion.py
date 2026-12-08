"""Purga de datos con vencimiento.

Los Terms of Service de Google Maps Platform permiten guardar el `place_id`
indefinidamente, pero el resto del contenido (nombre, dirección, teléfono, sitio)
sólo hasta 30 días. Este módulo hace que el proyecto cumpla sin perder utilidad.
La purga se corre a mano (`leadhunter purgar` o la acción del panel): no hay
ninguna tarea agendada.

- El `place_id` queda para siempre → el anti-duplicados nunca se rompe.
- Nuestro diagnóstico y el estado del lead quedan para siempre → son datos
  propios, generados por nosotros, no contenido de Google.
- Los campos que vinieron de Google se vacían al vencer.

Los leads que salieron de OpenStreetMap no se tocan: son ODbL y no tienen esta
restricción.
"""

from datetime import timedelta

from sqlalchemy import select

from .config import get_config
from .db import sesion
from .logging_setup import get_logger
from .models import (
    COLUMNAS_FICHA_GOOGLE,
    ESTADOS_TERMINALES,
    EstadoLead,
    Fuente,
    Lead,
    ahora,
)

log = get_logger(__name__)

# Los de siempre más la ficha completa (calificación, horarios, la respuesta
# cruda...). Las reseñas, que viven en su propia tabla, se borran aparte.
CAMPOS_DE_GOOGLE = (
    "nombre",
    "direccion",
    "telefono_original",
    "sitio_web",
    *COLUMNAS_FICHA_GOOGLE,
)

# Campos pesados que un lead descartado ya no necesita. El place_id, el estado y
# el diagnóstico NO están acá: son el registro de "a este ya lo miramos".
CAMPOS_PESADOS = (
    "nombre",
    "direccion",
    "telefono_original",
    "sitio_web",
    "detalle_diagnostico",
    "ultimo_error",
    # The Google card and its raw backup weigh more than everything above.
    *COLUMNAS_FICHA_GOOGLE,
)


def purgar_datos_vencidos(dry_run: bool = False) -> int:
    """Vacía los campos de Google en los leads vencidos. Devuelve cuántos tocó.

    `dry_run` cuenta y no toca. Existe para el botón del panel: esto borra
    nombre, dirección y teléfono, y "va a borrar 4.000 filas" es la única forma
    de que alguien pueda decidir si aprieta o no.
    """
    c = get_config()
    corte = ahora() - timedelta(days=c.dias_retencion_datos_google)

    with sesion() as s:
        vencidos = list(
            s.scalars(
                select(Lead).where(
                    Lead.fuente == Fuente.GOOGLE,
                    Lead.datos_refrescados_en < corte,
                    Lead.nombre.is_not(None),  # los ya purgados no se vuelven a mirar
                )
            )
        )

        if dry_run:
            return len(vencidos)

        purgados = 0
        for lead in vencidos:
            # Un lead a medio camino se refresca en la próxima corrida de
            # prospección; uno terminado ya no se necesita completo.
            if lead.estado not in ESTADOS_TERMINALES:
                log.debug("Lead %s vencido pero todavía activo, se refrescará", lead.id)

            for campo in CAMPOS_DE_GOOGLE:
                setattr(lead, campo, None)
            lead.resenas.clear()
            lead.datos_refrescados_en = None
            purgados += 1

    if purgados:
        log.info(
            "Purgados los datos de Google de %d leads (retención: %d días)",
            purgados,
            c.dias_retencion_datos_google,
        )
    return purgados


def compactar_descartados(dias_gracia: int = 7, dry_run: bool = False) -> int:
    """Deja en esqueleto los leads que ya no son leads. Devuelve cuántos compactó.

    Un negocio con una web que funciona bien no es un lead y no hay nada que
    venderle. La tentación es borrarlo, pero **el place_id es lo que evita
    volver a procesarlo**: si se borra, la próxima corrida lo redescubre, le
    pega otra vez a su sitio para auditarlo, y lo vuelve a descartar. Para
    siempre, cada vez, gastando requests.

    La solución es intermedia: se conserva el esqueleto que sirve de registro
    (place_id, rubro, ciudad, estado, diagnóstico, fechas) y se vacía todo lo
    pesado. Una fila pasa de ~2KB a ~150 bytes, que sobre 150.000 negocios es la
    diferencia entre 300MB y 20MB en un plan que da 500MB.

    Los días de gracia existen para poder mirar qué se descartó y por qué antes
    de que se vacíe.
    """
    corte = ahora() - timedelta(days=dias_gracia)

    with sesion() as s:
        candidatos = list(
            s.scalars(
                select(Lead).where(
                    # Con la tabla `vistos`, los descartados ya no viven acá. Esto
                    # queda para los que quedaron de antes de esa separación.
                    #
                    # NO_VENDIBLE no está en esta lista a propósito: son los
                    # WEB_OK, y se conservan enteros justamente porque son el
                    # mercado del producto de remodelación y el único segmento
                    # con vida probada. Vaciarles nombre, dirección, teléfono y
                    # URL sería tirar lo mismo que dejamos de tirar. No los
                    # agregues acá.
                    Lead.estado == EstadoLead.SIN_CONTACTO,
                    Lead.actualizado_en < corte,
                    Lead.nombre.is_not(None),
                )
            )
        )

        if dry_run:
            return len(candidatos)

        for lead in candidatos:
            for campo in CAMPOS_PESADOS:
                setattr(lead, campo, None)
            lead.resenas.clear()

    if candidatos:
        log.info(
            "Compactados %d leads descartados (se conserva el place_id como registro)",
            len(candidatos),
        )
    return len(candidatos)
