"""Cases the auditor used to misdiagnose, taken from the real base.

Each one was measured on the 373 audited websites: modern sites that build
their content with JavaScript came out as "minimal content", sites behind a
bot check came out as down, and pages that are not the business's own website
(a directory listing, a booking platform, a closed online store) came out as a
deficient website instead of "no website".
"""

import httpx
import pytest
import respx

from leadhunter.auditoria.auditor import Auditor
from leadhunter.models import Diagnostico, Vitalidad

CABEZA = (
    "<head><title>Electricidad Ejemplo</title>"
    '<meta name="viewport" content="width=device-width"></head>'
)

APP_REACT = f'<html>{CABEZA}<body><div id="root"></div><script src="/assets/index.js"></script></body></html>'
APP_NEXT = (
    f"<html>{CABEZA}<body><div>Kiosco Ejemplo</div>"
    '<script src="/_next/static/chunks/main-app.js"></script></body></html>'
)
APP_VUE_NOSCRIPT = (
    f"<html>{CABEZA}<body><noscript>We are sorry but this app does not work without "
    'JavaScript enabled.</noscript><div id="app"></div></body></html>'
)
APP_WIX = (
    '<html><head><title>Aberturas</title><meta name="viewport" content="width=device-width">'
    '<meta name="generator" content="Wix.com Website Builder"></head>'
    "<body><p>Aberturas</p></body></html>"
)
# Little text and no JavaScript at all: this one really is a thin page.
PAGINA_VACIA = f"<html>{CABEZA}<body><p>Electricidad.</p></body></html>"

DESAFIO_CLOUDFLARE = (
    "<html><head><title>Attention Required! | Cloudflare</title></head>"
    "<body>Sorry, you have been blocked.</body></html>"
)
DESAFIO_HOSTINGER = (
    "<html><head><title>Just a moment</title></head><body>"
    "Checking your browser before accessing. Just a moment..."
    '<script src="/hcdn-cgi/jschallenge"></script></body></html>'
)

TIENDA_SUSPENDIDA = (
    f"<html>{CABEZA}<body><h1>TIENDA EJEMPLO</h1>"
    "<p>La tienda fue momentáneamente suspendida</p></body></html>"
)
TIENDA_DADA_DE_BAJA = (
    f"<html>{CABEZA}<body><p>La tienda fue dada de baja. Si eres su dueño, "
    "ingresá a tu panel.</p></body></html>"
)


@pytest.fixture
async def auditor():
    a = Auditor(concurrencia=4, timeout=5)
    yield a
    await a.cerrar()


# --- Sites built with JavaScript ----------------------------------------


@pytest.mark.parametrize(
    "html", [APP_REACT, APP_NEXT, APP_VUE_NOSCRIPT, APP_WIX], ids=["react", "next", "vue", "wix"]
)
@respx.mock
async def test_una_web_armada_con_javascript_no_es_contenido_minimo(auditor: Auditor, html):
    respx.get("https://electricidad.com.ar").mock(return_value=httpx.Response(200, html=html))
    r = await auditor.auditar("https://electricidad.com.ar", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.WEB_OK
    assert r.detalle["armada_con_js"] is True
    assert r.detalle["contenido_minimo"] is False


@respx.mock
async def test_una_pagina_casi_vacia_sin_javascript_sigue_siendo_deficiente(auditor: Auditor):
    respx.get("https://electricidad.com.ar").mock(
        return_value=httpx.Response(200, html=PAGINA_VACIA)
    )
    r = await auditor.auditar("https://electricidad.com.ar", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.WEB_DEFICIENTE
    assert r.detalle["contenido_minimo"] is True
    assert r.detalle["armada_con_js"] is False


@respx.mock
async def test_un_proximamente_en_el_footer_no_marca_la_web_como_en_construccion(
    auditor: Auditor,
):
    """Una palabra suelta en el pie no convierte una web larga en un placeholder.

    Caso real: un sitio de 3.105 palabras con el newsletter deshabilitado del
    footer diciendo "próximamente". El auditor lo tomaba como "en construcción"
    y lo mandaba a SIN_WEB.
    """
    relleno = " ".join(["contenido"] * 400)
    html = (
        f"<html>{CABEZA}<body><h1>Software Factory</h1>"
        f"<p>{relleno}</p>"
        "<footer><h4>Newsletter <span>próximamente</span></h4></footer>"
        "</body></html>"
    )
    respx.get("https://software-factory-ejemplo.com/").mock(
        return_value=httpx.Response(200, html=html)
    )
    r = await auditor.auditar("https://software-factory-ejemplo.com/", "011 15-3456-7890")
    assert r.detalle["en_construccion"] is False
    assert r.diagnostico is Diagnostico.WEB_OK


# --- Bot checks -----------------------------------------------------------


@respx.mock
async def test_un_403_de_cloudflare_es_una_web_viva_que_no_deja_mirar(auditor: Auditor):
    respx.get("https://ferreteria-ejemplo.com.ar").mock(
        return_value=httpx.Response(
            403, html=DESAFIO_CLOUDFLARE, headers={"server": "cloudflare", "cf-ray": "8a1b"}
        )
    )
    r = await auditor.auditar("https://ferreteria-ejemplo.com.ar", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.WEB_OK
    assert r.detalle["bloqueo_anti_bot"] is True
    assert r.vitalidad is Vitalidad.WEB_RESPONDE
    assert not r.es_vendible


@respx.mock
async def test_el_desafio_de_hostinger_no_cuenta_como_contenido_minimo(auditor: Auditor):
    respx.get("https://window.ar").mock(return_value=httpx.Response(200, html=DESAFIO_HOSTINGER))
    r = await auditor.auditar("https://window.ar", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.WEB_OK
    assert r.detalle["bloqueo_anti_bot"] is True


@respx.mock
async def test_un_403_comun_sigue_siendo_web_caida(auditor: Auditor):
    respx.get("https://rota.com.ar").mock(
        return_value=httpx.Response(403, html="<h1>Forbidden</h1>", headers={"server": "nginx"})
    )
    r = await auditor.auditar("https://rota.com.ar", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.WEB_CAIDA
    assert not r.detalle.get("bloqueo_anti_bot")


# --- Pages that are not the business's own website -------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://www.gurugo.com.ar/fichas/negocio-ejemplo",
        "https://laguiaclub.com/san-pedro/negocio",
        "https://www.farmaciasdeturnoen.com/buenos-aires/san-pedro",
        "https://menu.fu.do/bar-ejemplo",
        "https://www.turnosconqr.com/estudio-ejemplo",
        "https://ejemplo.site.agendapro.com/ar/sucursal",
    ],
)
@respx.mock
async def test_una_pagina_en_una_plataforma_ajena_es_sin_web(auditor: Auditor, url):
    # No route is mocked: the auditor must not even fetch it.
    r = await auditor.auditar(url, "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.SIN_WEB
    assert r.detalle["plataforma_ajena"] is True
    assert r.vitalidad is Vitalidad.SIN_SENIAL
    assert r.es_vendible


@respx.mock
async def test_una_web_que_redirige_a_una_plataforma_ajena_es_sin_web(auditor: Auditor):
    respx.get("https://cafe.com.ar").mock(
        return_value=httpx.Response(302, headers={"location": "https://menu.fu.do/cafe"})
    )
    respx.get("https://menu.fu.do/cafe").mock(return_value=httpx.Response(200, html=APP_REACT))
    r = await auditor.auditar("https://cafe.com.ar", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.SIN_WEB
    assert r.detalle["plataforma_ajena"] is True


@respx.mock
async def test_una_web_que_redirige_a_instagram_es_solo_redes(auditor: Auditor):
    respx.get("https://carnes.com.ar").mock(
        return_value=httpx.Response(
            301, headers={"location": "https://www.instagram.com/carniceria.ejemplo"}
        )
    )
    respx.get("https://www.instagram.com/carniceria.ejemplo").mock(
        return_value=httpx.Response(200, html="<html><body>Instagram</body></html>")
    )
    r = await auditor.auditar("https://carnes.com.ar", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.SOLO_REDES
    assert r.redes["instagram"] == "https://www.instagram.com/carniceria.ejemplo"


@respx.mock
async def test_la_web_de_un_organismo_publico_sigue_siendo_su_web(auditor: Auditor):
    respx.get("https://inta.gob.ar/sanpedro").mock(return_value=httpx.Response(200, html=APP_REACT))
    r = await auditor.auditar("https://inta.gob.ar/sanpedro", None)
    assert r.diagnostico is Diagnostico.WEB_OK
    assert not r.detalle.get("plataforma_ajena")


@respx.mock
async def test_un_wa_link_como_web_da_el_whatsapp_del_negocio(auditor: Auditor):
    respx.get("https://wa.link/abc123").mock(
        return_value=httpx.Response(
            302, headers={"location": "https://api.whatsapp.com/send?phone=543329512345"}
        )
    )
    respx.get("https://api.whatsapp.com/send").mock(return_value=httpx.Response(200, html="ok"))
    r = await auditor.auditar("https://wa.link/abc123", "03329 40-1234")
    assert r.diagnostico is Diagnostico.SIN_WEB
    assert r.detalle["plataforma_ajena"] is True
    assert r.telefono_e164 == "+5493329512345"
    assert r.origen_telefono == "link_whatsapp"
    assert r.vitalidad is Vitalidad.WHATSAPP_PUBLICADO


@respx.mock
async def test_un_desafio_anti_bot_al_final_de_una_pagina_larga_se_detecta(auditor: Auditor):
    relleno = "<div>" + "x" * 50_000 + "</div>"
    html = DESAFIO_HOSTINGER.replace("<body>", f"<body>{relleno}")
    respx.get("https://window.ar").mock(return_value=httpx.Response(200, html=html))
    r = await auditor.auditar("https://window.ar", "011 15-3456-7890")
    assert r.detalle["bloqueo_anti_bot"] is True


# --- Closed online stores ----------------------------------------------------


@pytest.mark.parametrize("html", [TIENDA_SUSPENDIDA, TIENDA_DADA_DE_BAJA])
@respx.mock
async def test_una_tienda_suspendida_es_sin_web(auditor: Auditor, html):
    respx.get("https://martina.com").mock(return_value=httpx.Response(200, html=html))
    r = await auditor.auditar("https://martina.com", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.SIN_WEB
    assert r.detalle["tienda_cerrada"] is True


@respx.mock
async def test_una_tienda_shopify_con_contrasena_es_sin_web(auditor: Auditor):
    # The more specific route goes first: respx would match the home's for both.
    respx.get("https://tienda-ejemplo.com/password").mock(
        return_value=httpx.Response(200, html=f"<html>{CABEZA}<body>Opening soon</body></html>")
    )
    respx.get("https://tienda-ejemplo.com").mock(
        return_value=httpx.Response(
            302, headers={"location": "https://tienda-ejemplo.com/password"}
        )
    )
    r = await auditor.auditar("https://tienda-ejemplo.com", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.SIN_WEB
    assert r.detalle["tienda_cerrada"] is True
