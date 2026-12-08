"""Normalización y filtrado de direcciones de email.

No toda dirección que aparece en una base sirve para prospectar. Hay que sacar
las de sistemas automáticos (noreply@), las de plantillas sin llenar
(tu@email.com), y las genéricas de plataformas que no llegan a ninguna persona.

Acá no se manda nada: esto decide si una cadena de texto es una dirección
aprovechable, y esa pregunta se la hace la prospección al guardar un lead.
"""

import re

# No es la regex "perfecta" de RFC 5322 — esa es inmanejable y de todos modos no
# garantiza que la casilla exista. Alcanza con descartar lo obviamente roto.
PATRON_EMAIL = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}$")

# Buzones que no lee nadie o que rebotan por diseño.
PREFIJOS_AUTOMATICOS = (
    "noreply",
    "no-reply",
    "donotreply",
    "no_reply",
    "mailer-daemon",
    "postmaster",
    "abuse",
    "webmaster@wordpress",
)

# Restos de plantilla que quedaron cargados como si fueran el mail del negocio.
EMAILS_DE_EJEMPLO = (
    "tu@email.com",
    "tuemail@ejemplo.com",
    "email@ejemplo.com",
    "ejemplo@ejemplo.com",
    "correo@ejemplo.com",
    "nombre@dominio.com",
    "usuario@dominio.com",
    "test@test.com",
    "example@example.com",
    "info@example.com",
    "sample@email.com",
)

# Dominios que no son del negocio sino de la plataforma que lo aloja.
DOMINIOS_DE_PLATAFORMA = (
    "sentry.io",
    "wixpress.com",
    "wordpress.org",
    "godaddy.com",
    "squarespace.com",
    "facebook.com",
    "instagram.com",
    "sentry.wixpress.com",
)


def normalizar_email(crudo: str | None) -> str | None:
    """Devuelve la dirección en minúsculas y sin adornos, o None si no sirve."""
    if not crudo:
        return None

    texto = crudo.strip().lower()
    texto = texto.removeprefix("mailto:")
    # Formatos tipo "Juan Pérez <juan@gmail.com>"
    if m := re.search(r"<([^>]+)>", texto):
        texto = m.group(1).strip()
    texto = texto.split("?")[0].strip().strip(".,;:")

    if not PATRON_EMAIL.match(texto):
        return None
    return texto


def es_email_util(email: str | None) -> bool:
    """True si vale la pena escribirle a esa dirección."""
    normalizado = normalizar_email(email)
    if normalizado is None:
        return False

    usuario, _, dominio = normalizado.partition("@")

    if any(usuario.startswith(p) for p in PREFIJOS_AUTOMATICOS):
        return False
    if normalizado in EMAILS_DE_EJEMPLO:
        return False
    if any(dominio == d or dominio.endswith("." + d) for d in DOMINIOS_DE_PLATAFORMA):
        return False
    # Una dirección de una sola letra suele ser basura de parseo.
    return len(usuario) >= 2


def es_dominio_propio(email: str) -> bool:
    """True si el dominio es del negocio y no una casilla gratuita.

    Sirve para priorizar: `contacto@gimnasioolimpo.com.ar` es más profesional y
    tiende a leerse más que un Gmail personal. Pero ojo, en los datos reales de
    Argentina la enorme mayoría son Gmail y Hotmail del dueño, y ésos convierten
    bien justamente porque llegan directo a quien decide.
    """
    gratuitos = {
        "gmail.com",
        "hotmail.com",
        "hotmail.com.ar",
        "outlook.com",
        "outlook.com.ar",
        "yahoo.com",
        "yahoo.com.ar",
        "live.com",
        "live.com.ar",
        "icloud.com",
        "aol.com",
        "protonmail.com",
        "fibertel.com.ar",
        "speedy.com.ar",
    }
    return email.partition("@")[2] not in gratuitos
