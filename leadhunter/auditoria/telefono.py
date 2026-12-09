"""Normalización de teléfonos argentinos a E.164, que es más traicionero de lo que parece.

Los formatos que vas a encontrar en la vida real para el MISMO número:

    0221 15-4123456      (nacional con 0 y 15)
    221 4123456          (sin prefijos)
    +54 221 15 4123456   (internacional con 15, técnicamente mal formado)
    +54 9 221 4123456    (la forma correcta)
    (0221) 412-3456      (línea fija)

WhatsApp sólo acepta el formato `549` + área + número, sin el 0 y sin el 15.
Meter esto a mano con regex es una fábrica de bugs, así que usamos libphonenumber
(la misma librería que usa Google) vía `phonenumbers`.
"""

import re

import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberType

from ..logging_setup import get_logger

log = get_logger(__name__)

TIPOS_MOVILES = {
    PhoneNumberType.MOBILE,
    PhoneNumberType.FIXED_LINE_OR_MOBILE,
}

# Números que aparecen en las webs pero no son de un negocio en particular:
# 0800/0810 (líneas gratuitas de cadenas) y 0600 (premium).
#
# OJO: no agregar acá "+54911". Parece el 911 de emergencias pero es el prefijo
# de TODOS los celulares de Buenos Aires (+54 9 11 ...), que son la mayoría de
# los leads del país. Tenerlo en esta lista descartaba silenciosamente casi todo.
PREFIJOS_INUTILES = ("+54800", "+54810", "+54600")


def normalizar_telefono(crudo: str, pais: str = "AR") -> tuple[str, bool] | None:
    """Devuelve (numero_e164, es_movil) o None si el número no sirve.

    `es_movil` importa porque un celular casi seguro tiene WhatsApp y una línea
    fija casi seguro que no (salvo WhatsApp Business, que existe pero es minoría).
    """
    if not crudo:
        return None

    texto = crudo.strip()
    try:
        numero = phonenumbers.parse(texto, pais)
    except NumberParseException:
        return None

    if not phonenumbers.is_valid_number(numero):
        # Caso típico argentino: "+54 221 15 4123456" con el 15 adentro, que
        # libphonenumber rechaza. Se saca el 15 y se reintenta.
        limpio = re.sub(r"(?<=\d)\s*15\s*(?=\d)", "", texto, count=1)
        if limpio != texto:
            try:
                numero = phonenumbers.parse(limpio, pais)
            except NumberParseException:
                return None
        if not phonenumbers.is_valid_number(numero):
            return None

    e164 = phonenumbers.format_number(numero, phonenumbers.PhoneNumberFormat.E164)
    if any(e164.startswith(p) for p in PREFIJOS_INUTILES):
        return None

    tipo = phonenumbers.number_type(numero)
    es_movil = tipo in TIPOS_MOVILES or _celular_sin_9_en_area_de_4(numero, pais)

    # Argentina: los móviles en E.164 llevan el 9 después del +54. Si
    # libphonenumber lo marcó como móvil pero no puso el 9, lo agregamos —
    # sin eso el link de wa.me no abre el chat.
    if es_movil and pais == "AR" and e164.startswith("+54") and not e164.startswith("+549"):
        e164 = "+549" + e164[3:]

    return e164, es_movil


def _celular_sin_9_en_area_de_4(numero: phonenumbers.PhoneNumber, pais: str) -> bool:
    """True for an AR number without the 9 whose 4-digit area leaves a local number not starting with 4.

    Google writes mobiles without the 9, so libphonenumber calls them FIXED_LINE.
    In 4-digit areas (San Pedro and Baradero are 3329) the local number has 6
    digits and landlines start with 4 (San Pedro 43x/44x, Baradero 48x); any
    other first digit is a mobile. Shorter areas are left alone: in La Plata or
    Buenos Aires a mobile can start with 4 or 5 too.
    """
    if pais != "AR" or numero.country_code != 54:
        return False
    nsn = phonenumbers.national_significant_number(numero)
    if nsn.startswith("9"):
        return False
    largo_area = phonenumbers.length_of_geographical_area_code(numero)
    local = nsn[largo_area:]
    return largo_area == 4 and len(local) == 6 and not local.startswith("4")


def extraer_telefonos_de_texto(texto: str, pais: str = "AR", limite: int = 10) -> list[str]:
    """Saca todos los teléfonos válidos de un bloque de texto (HTML ya limpiado).

    Usa el matcher de libphonenumber en vez de una regex propia: reconoce los
    formatos reales sin que haya que enumerarlos.
    """
    encontrados: list[str] = []
    vistos: set[str] = set()

    for match in phonenumbers.PhoneNumberMatcher(texto, pais):
        resultado = normalizar_telefono(
            phonenumbers.format_number(match.number, phonenumbers.PhoneNumberFormat.E164),
            pais,
        )
        if resultado is None:
            continue
        e164, _ = resultado
        if e164 not in vistos:
            vistos.add(e164)
            encontrados.append(e164)
        if len(encontrados) >= limite:
            break

    return encontrados


def es_ambiguo_ar(e164: str) -> bool:
    """True si es un número argentino del que NO se puede saber si es celular.

    En Argentina lo único que distingue un móvil de una fija en E.164 es el 9
    después del +54. Un número guardado como `+542214774870` puede ser cualquiera
    de las dos cosas, y no hay forma de averiguarlo: libphonenumber le dice
    FIXED_LINE porque le falta el 9, pero si se lo agregás da un móvil válido.

    Y esto no es un caso raro: en Overture Maps, 160 de 190 teléfonos de
    gimnasios de La Plata vienen así. Tratarlos como fijas descartaba de hecho al
    84% de los leads.
    """
    return e164.startswith("+54") and not e164.startswith("+549")


def variante_whatsapp(e164: str, pais: str = "AR") -> str:
    """La forma del número con la que conviene intentar el link de WhatsApp.

    Ante la duda se asume móvil: un negocio que atiende por WhatsApp lo hace
    desde un celular. Si no era, WhatsApp avisa que el número no existe y el
    costo fue un toque de pantalla.
    """
    if pais == "AR" and es_ambiguo_ar(e164):
        return "+549" + e164[3:]
    return e164


def numero_desde_link_whatsapp(url: str, pais: str = "AR") -> str | None:
    """Extrae el número de un link wa.me / api.whatsapp.com.

    Es la fuente de teléfono más confiable que existe para este proyecto: si el
    negocio publicó ese link, ese número tiene WhatsApp con certeza.
    """
    m = re.search(r"(?:wa\.me/|phone=)(\+?\d[\d\s\-]{6,})", url)
    if not m:
        return None
    crudo = re.sub(r"[\s\-]", "", m.group(1))
    if not crudo.startswith("+"):
        crudo = "+" + crudo
    resultado = normalizar_telefono(crudo, pais)
    return resultado[0] if resultado else None


def pais_del_telefono(telefono: str | None) -> str | None:
    """The country of a number written with its +code ("+598 ..." -> "UY").

    Google gives every phone that way, so a business carries its own country
    even when the program was told none. None for a national number.
    """
    if not telefono or not telefono.strip().startswith("+"):
        return None
    try:
        region = phonenumbers.region_code_for_number(phonenumbers.parse(telefono, None))
    except NumberParseException:
        return None
    return region if region and region != "ZZ" else None
