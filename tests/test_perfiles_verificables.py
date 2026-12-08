"""Tests de qué perfil social se puede nombrar en un mensaje y cuál no.

El costo de equivocarse es asimétrico y por eso el criterio es conservador. Si
se descarta un perfil que era real, el lead sigue siendo lead: se lo trata como
SIN_WEB y el mensaje habla de que no tiene página, que es verdad igual. Si se
acepta uno que no era real, el mensaje le afirma al dueño algo que no pasó
("vi que tenés Facebook") y ese lead está quemado.
"""

import pytest

from leadhunter.prospeccion.urls import filtrar_redes_verificables, perfil_verificable

# --- Facebook: el caso que motivó todo ------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://www.facebook.com/112066291129933",
        "https://facebook.com/957621484428914/",
        "https://www.facebook.com/profile.php?id=100063",
        "https://www.facebook.com/",
        "https://www.facebook.com",
    ],
)
def test_el_facebook_sin_nombre_no_se_puede_nombrar(url: str):
    assert not perfil_verificable("facebook", url)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.facebook.com/EsteticaCorpoBeloLP",
        # Meta le pega el id al final del nombre; sigue habiendo un nombre.
        "https://www.facebook.com/Estilo-Urbano-Unisex-101122852445606/",
    ],
)
def test_el_facebook_con_nombre_si(url: str):
    assert perfil_verificable("facebook", url)


# --- El resto de las redes ------------------------------------------------


def test_instagram_con_usuario_cuenta():
    assert perfil_verificable("instagram", "https://www.instagram.com/pausa.ritualfacial/")


def test_instagram_sin_usuario_no_cuenta():
    assert not perfil_verificable("instagram", "https://instagram.com/")


def test_linktree_cuenta():
    """Nadie termina con un Linktree sin haberlo creado a propósito."""
    assert perfil_verificable("linktree", "https://linktr.ee/EsteticaCorpoBeloLP")


@pytest.mark.parametrize(
    "tipo,url",
    [
        # El WhatsApp es un canal de contacto, no presencia online: ya lo maneja
        # el auditor por su lado y no es algo que se le "muestre" a nadie.
        ("whatsapp", "https://wa.me/5492211234567"),
        ("marketplace", "https://mercadolibre.com.ar/algo"),
        ("web", "https://gimnasioolimpo.com.ar"),
    ],
)
def test_lo_que_no_es_presencia_social_no_cuenta(tipo: str, url: str):
    assert not perfil_verificable(tipo, url)


# --- El filtro completo ---------------------------------------------------


def test_filtrar_deja_solo_lo_nombrable():
    redes = {
        "facebook": "https://www.facebook.com/112066291129933",
        "instagram": "https://www.instagram.com/griffintraining__/",
    }
    assert filtrar_redes_verificables(redes) == {
        "instagram": "https://www.instagram.com/griffintraining__/"
    }


def test_filtrar_sin_redes_no_explota():
    assert filtrar_redes_verificables({}) == {}
