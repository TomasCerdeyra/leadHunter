"""Lead score (0-100): how good a business is to call and offer a website.

It replaced a "listing quality" score built for Overture, whose main input was
Overture's `confidence`. Google has no such field, so every Google lead got the
same assumed value and the whole base landed between 50 and 69: the panel's
"70+" filter always returned nothing and "40+" returned everything. That score
also rewarded having a website, the opposite of what we sell.

Four parts, each measured on the San Pedro base (1,496 Google leads,
2026-12-03):

| Part             | Points | What it rewards                                    |
|------------------|--------|----------------------------------------------------|
| Needs a website  | 0-30   | The diagnosis: no website or only social profiles  |
| Can be reached   | 0-25   | Certain mobile > other phone > email; Instagram +5 |
| Is alive         | 0-25   | `Vitalidad`: a review in the last year is the best |
| Has customers    | 0-20   | Number of Google reviews                           |

A business Google reports closed gets at most `TOPE_CERRADO`: whatever the
rest says, it is not someone to call today.
"""

from .models import Diagnostico, Vitalidad

# Before the audit there is no diagnosis yet; the provider's website field is
# the only hint.
PUNTOS_NECESITA_WEB = {
    Diagnostico.SIN_WEB: 30,
    Diagnostico.SOLO_REDES: 30,
    Diagnostico.WEB_CAIDA: 25,
    Diagnostico.WEB_VIEJA: 20,
    Diagnostico.WEB_DEFICIENTE: 15,
    Diagnostico.WEB_OK: 0,
}
PUNTOS_SIN_AUDITAR_SIN_WEB = 30
PUNTOS_SIN_AUDITAR_CON_WEB = 10

PUNTOS_CELULAR = 25  # a mobile we are sure of: WhatsApp works
PUNTOS_TELEFONO = 15  # a landline or an Argentine number without the 9
PUNTOS_SOLO_EMAIL = 10
PUNTOS_INSTAGRAM = 5  # one more channel; the part is capped at PUNTOS_CONTACTO_MAX
PUNTOS_CONTACTO_MAX = 25

PUNTOS_VITALIDAD = {
    Vitalidad.GOOGLE_ACTIVO: 25,
    Vitalidad.WHATSAPP_PUBLICADO: 20,
    Vitalidad.WEB_RESPONDE: 15,
    Vitalidad.GOOGLE_ABIERTO: 10,
    Vitalidad.SIN_SENIAL: 5,
    Vitalidad.DESCONOCIDA: 5,
    Vitalidad.GOOGLE_CERRADO: 0,
}

# (minimum reviews, points), highest first. In San Pedro 424 of 1,496 have no
# review and 128 have 100 or more; these steps split the rest evenly enough.
PUNTOS_RESENAS = ((50, 20), (15, 15), (5, 10), (1, 5))

TOPE_CERRADO = 10


def calcular_puntaje(
    diagnostico: Diagnostico | None = None,
    tiene_web: bool = False,
    telefono: str | None = None,
    tiene_email: bool = False,
    tiene_instagram: bool = False,
    vitalidad: Vitalidad | None = None,
    cantidad_resenas: int | None = None,
) -> int:
    """The lead score. Pure function.

    `telefono` is "movil" (certain mobile), "otro" (any other number) or None.
    """
    if diagnostico is None:
        puntos = PUNTOS_SIN_AUDITAR_CON_WEB if tiene_web else PUNTOS_SIN_AUDITAR_SIN_WEB
    else:
        puntos = PUNTOS_NECESITA_WEB.get(diagnostico, 0)

    if telefono == "movil":
        contacto = PUNTOS_CELULAR
    elif telefono:
        contacto = PUNTOS_TELEFONO
    elif tiene_email:
        contacto = PUNTOS_SOLO_EMAIL
    else:
        contacto = 0
    if tiene_instagram:
        contacto += PUNTOS_INSTAGRAM
    puntos += min(contacto, PUNTOS_CONTACTO_MAX)

    vitalidad = vitalidad or Vitalidad.DESCONOCIDA
    puntos += PUNTOS_VITALIDAD.get(vitalidad, 0)

    resenas = cantidad_resenas or 0
    puntos += next((p for minimo, p in PUNTOS_RESENAS if resenas >= minimo), 0)

    if vitalidad is Vitalidad.GOOGLE_CERRADO:
        puntos = min(puntos, TOPE_CERRADO)
    return max(0, min(100, puntos))


def puntaje_de_lead(lead) -> int:
    """The score of a saved `Lead`, with whatever the audit already found.

    Before the audit the lead has no `Contacto` yet: a raw provider phone
    counts as "otro", since nobody checked whether it is a mobile.
    """
    if lead.contacto is not None:
        telefono = "movil" if lead.contacto.es_movil else "otro"
    else:
        telefono = "otro" if lead.telefono_original else None
    detalle = lead.detalle_diagnostico or {}
    return calcular_puntaje(
        diagnostico=lead.diagnostico,
        tiene_web=bool(lead.sitio_web),
        telefono=telefono,
        tiene_email=lead.contacto_email is not None
        or bool(detalle.get("email") or detalle.get("email_web")),
        tiene_instagram=bool(lead.tiene_instagram),
        vitalidad=lead.vitalidad,
        cantidad_resenas=lead.cantidad_resenas,
    )
