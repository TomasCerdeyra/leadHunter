"""Tests de normalización de teléfonos argentinos.

El caso que motiva la mitad de estos tests: un bug donde `+54911...` estaba en la
lista de prefijos a descartar (parecía el 911 de emergencias) y eso rechazaba en
silencio a todos los celulares de Buenos Aires.
"""

import pytest

from leadhunter.auditoria.telefono import (
    extraer_telefonos_de_texto,
    normalizar_telefono,
    numero_desde_link_whatsapp,
)


@pytest.mark.parametrize(
    "entrada",
    [
        "011 15-3456-7890",
        "11 15 3456 7890",
        "+5491134567890",
        "+54 9 11 3456-7890",
        "(011) 15-3456-7890",
    ],
)
def test_celulares_porteños_todos_al_mismo_e164(entrada: str):
    """Todas estas escrituras son el mismo número y tienen que converger."""
    resultado = normalizar_telefono(entrada)
    assert resultado is not None, f"{entrada!r} fue rechazado y es un celular válido"
    e164, es_movil = resultado
    assert e164 == "+5491134567890"
    assert es_movil is True


@pytest.mark.parametrize(
    "entrada,esperado",
    [
        ("0221 15-4123456", "+5492214123456"),
        ("221 15 4123456", "+5492214123456"),
        ("+54 9 221 412-3456", "+5492214123456"),
    ],
)
def test_celulares_del_interior(entrada: str, esperado: str):
    resultado = normalizar_telefono(entrada)
    assert resultado is not None
    assert resultado[0] == esperado
    assert resultado[1] is True


def test_los_moviles_llevan_el_9_para_que_wa_me_funcione():
    """Sin el 9 después del +54, el link de WhatsApp no abre el chat."""
    e164, _ = normalizar_telefono("011 15-3456-7890")
    assert e164.startswith("+549")


@pytest.mark.parametrize(
    "entrada,esperado",
    [
        ("+54 221 4123456", "+542214123456"),
        ("(0221) 412-3456", "+542214123456"),
    ],
)
def test_lineas_fijas_se_marcan_como_no_moviles(entrada: str, esperado: str):
    resultado = normalizar_telefono(entrada)
    assert resultado is not None
    e164, es_movil = resultado
    assert e164 == esperado
    assert es_movil is False
    assert not e164.startswith("+549"), "una fija no lleva el 9"


@pytest.mark.parametrize(
    "basura", ["", "no es un telefono", "4123456", "0800-333-1234", "0810-222-3333", "123"]
)
def test_se_rechaza_lo_que_no_sirve(basura: str):
    assert normalizar_telefono(basura) is None


def test_el_15_mal_puesto_se_tolera():
    """'+54 221 15 4123456' está técnicamente mal formado pero se ve todo el tiempo."""
    resultado = normalizar_telefono("+54 221 15 4123456")
    assert resultado is not None
    assert resultado[0] == "+5492214123456"


# --- Links de WhatsApp ----------------------------------------------------


@pytest.mark.parametrize(
    "url,esperado",
    [
        ("https://wa.me/5492214123456", "+5492214123456"),
        ("https://wa.me/+5492214123456", "+5492214123456"),
        ("http://wa.me/5491134567890?text=hola", "+5491134567890"),
        ("https://api.whatsapp.com/send?phone=5491134567890&text=hola", "+5491134567890"),
        ("https://api.whatsapp.com/send/?phone=5492214123456", "+5492214123456"),
    ],
)
def test_numero_desde_link_whatsapp(url: str, esperado: str):
    assert numero_desde_link_whatsapp(url) == esperado


def test_link_whatsapp_sin_numero():
    assert numero_desde_link_whatsapp("https://wa.me/") is None
    assert numero_desde_link_whatsapp("https://instagram.com/negocio") is None


# --- Extracción desde texto ----------------------------------------------


def test_extraer_telefonos_de_texto():
    texto = "Turnos al 0221 15-4123456 o fijo (0221) 412-3456. También 011 15-3456-7890."
    encontrados = extraer_telefonos_de_texto(texto)
    assert "+5492214123456" in encontrados
    assert "+5491134567890" in encontrados


def test_extraer_no_duplica():
    texto = "Llamá al 011 15-3456-7890, repetimos: 011 15-3456-7890"
    assert extraer_telefonos_de_texto(texto) == ["+5491134567890"]


def test_extraer_respeta_el_limite():
    texto = " ".join(f"011 15-3456-78{i:02d}" for i in range(20))
    assert len(extraer_telefonos_de_texto(texto, limite=3)) <= 3


# --- Números ambiguos (el 84% de los datos reales) ------------------------
#
# En Argentina lo único que separa un móvil de una fija en E.164 es el 9 después
# del +54. Las bases de datos suelen omitirlo, y entonces el número es
# indistinguible. Tratarlos como fija descartaba a la mayoría de los leads.


@pytest.mark.parametrize(
    "e164",
    ["+542214774870", "+541143214321", "+542215565244", "+543514567890"],
)
def test_los_numeros_ar_sin_9_son_ambiguos(e164: str):
    from leadhunter.auditoria.telefono import es_ambiguo_ar

    assert es_ambiguo_ar(e164)


@pytest.mark.parametrize("e164", ["+5492214774870", "+5491143214321"])
def test_los_numeros_con_9_no_son_ambiguos(e164: str):
    from leadhunter.auditoria.telefono import es_ambiguo_ar

    assert not es_ambiguo_ar(e164)


def test_un_numero_extranjero_no_es_ambiguo():
    from leadhunter.auditoria.telefono import es_ambiguo_ar

    assert not es_ambiguo_ar("+5511987654321")  # Brasil


def test_ante_la_duda_se_prueba_como_celular():
    from leadhunter.auditoria.telefono import variante_whatsapp

    assert variante_whatsapp("+542214774870") == "+5492214774870"


def test_un_movil_confirmado_no_se_toca():
    from leadhunter.auditoria.telefono import variante_whatsapp

    assert variante_whatsapp("+5492214774870") == "+5492214774870"


def test_agregar_el_9_da_un_movil_valido():
    """La razón por la que el número es ambiguo y no simplemente una fija."""
    import phonenumbers
    from phonenumbers import PhoneNumberType

    from leadhunter.auditoria.telefono import variante_whatsapp

    n = phonenumbers.parse(variante_whatsapp("+542214774870"), "AR")
    assert phonenumbers.is_valid_number(n)
    assert phonenumbers.number_type(n) == PhoneNumberType.MOBILE


@pytest.mark.parametrize(
    "entrada,esperado",
    [
        ("+543329568123", "+5493329568123"),  # San Pedro, written by Google without the 9
        ("03329 62-0000", "+5493329620000"),
        ("3329 365432", "+5493329365432"),
    ],
)
def test_area_de_4_cifras_sin_4_adelante_es_celular(entrada: str, esperado: str):
    """In a 4-digit area (6-digit local number) landlines start with 4: the rest are mobiles."""
    assert normalizar_telefono(entrada) == (esperado, True)


@pytest.mark.parametrize(
    "entrada,esperado",
    [
        ("+543329438123", "+543329438123"),  # San Pedro landline
        ("03329 48-1234", "+543329481234"),  # Baradero landline
    ],
)
def test_area_de_4_cifras_con_4_adelante_sigue_siendo_fija(entrada: str, esperado: str):
    assert normalizar_telefono(entrada) == (esperado, False)


def test_areas_mas_cortas_no_cambian():
    """In 2- and 3-digit areas a mobile can also start with 4 or 5: no guessing there."""
    assert normalizar_telefono("+542215123456") == ("+542215123456", False)
    assert normalizar_telefono("+541156789012") == ("+541156789012", False)
