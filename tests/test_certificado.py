"""Tests del certificado roto como hallazgo vendible.

Antes el auditor pedía todo con `verify=False`: podía leer el sitio, pero no se
enteraba de que el certificado estaba mal. Un sitio con el certificado vencido
salía WEB_OK y se archivaba como si estuviera perfecto — perdiendo justamente
uno de los mejores argumentos que hay, porque Chrome le pone al visitante una
pantalla roja de advertencia antes de dejarlo entrar.
"""

import ssl

import httpx
import pytest
import respx

from leadhunter.auditoria.auditor import (
    Auditor,
    _es_error_de_certificado,
    _motivo_de_certificado,
    resumir_problemas,
)
from leadhunter.models import Diagnostico

WEB_SANA = """
<html><head><title>Gimnasio Olimpo</title>
<meta name="viewport" content="width=device-width">
<meta name="description" content="Gimnasio en La Plata">
</head><body>
<p>Somos un gimnasio de La Plata con más de veinte años de trayectoria en el
barrio. Tenemos musculación, clases grupales, spinning y funcional, con
profesores recibidos y horarios de corrido de lunes a sábado. Vení a conocernos
y hacé la clase de prueba sin cargo. Planes mensuales y trimestrales.</p>
</body></html>
"""


def _error_ssl(mensaje: str) -> httpx.ConnectError:
    """Arma el error tal como lo entrega httpx: el de OpenSSL adentro."""
    error = httpx.ConnectError(f"[SSL: CERTIFICATE_VERIFY_FAILED] {mensaje}")
    try:
        raise ssl.SSLCertVerificationError(mensaje)
    except ssl.SSLCertVerificationError as causa:
        error.__cause__ = causa
    return error


@pytest.fixture
def auditor():
    return Auditor(concurrencia=2, timeout=5.0)


# --- Reconocer el error ---------------------------------------------------


def test_reconoce_el_error_de_certificado():
    assert _es_error_de_certificado(_error_ssl("certificate has expired"))


def test_no_confunde_un_dns_caido_con_un_certificado():
    """Si los confundiera, un dominio que no existe saldría WEB_DEFICIENTE en
    vez de WEB_CAIDA, y el mensaje hablaría del certificado de una web que no
    existe."""
    assert not _es_error_de_certificado(httpx.ConnectError("Name or service not known"))


@pytest.mark.parametrize(
    "mensaje,esperado",
    [
        ("certificate has expired", "el certificado está vencido"),
        ("self-signed certificate", "el certificado es casero, no lo firmó nadie"),
        ("Hostname mismatch, certificate is not valid", "el certificado es de otro dominio"),
        ("unable to get local issuer certificate", "falta parte de la cadena del certificado"),
        ("algo que no conocemos", "el certificado no es válido"),
    ],
)
def test_traduce_el_motivo_a_criollo(mensaje: str, esperado: str):
    """A 'SSLCertVerificationError' means nothing to a business owner."""
    assert _motivo_de_certificado(_error_ssl(mensaje)) == esperado


# --- El auditor completo --------------------------------------------------


@respx.mock
async def test_el_sitio_con_certificado_roto_se_mira_igual_y_queda_anotado(auditor: Auditor):
    ruta = respx.get("https://vencido.com.ar")
    ruta.side_effect = [
        _error_ssl("certificate has expired"),  # el cliente que verifica
        httpx.Response(200, html=WEB_SANA),  # el reintento sin verificar
    ]

    r = await auditor.auditar("https://vencido.com.ar", "011 15-3456-7890")

    assert r.detalle["cert_invalido"] is True
    assert r.detalle["cert_motivo"] == "el certificado está vencido"
    assert r.detalle["responde"] is True, "el sitio se leyó igual"
    assert r.diagnostico is Diagnostico.WEB_DEFICIENTE, (
        "sin esto el sitio salía WEB_OK y se descartaba"
    )
    await auditor.cerrar()


@respx.mock
async def test_el_motivo_llega_al_mensaje_en_castellano(auditor: Auditor):
    ruta = respx.get("https://vencido.com.ar")
    ruta.side_effect = [
        _error_ssl("certificate has expired"),
        httpx.Response(200, html=WEB_SANA),
    ]

    r = await auditor.auditar("https://vencido.com.ar", "011 15-3456-7890")
    problemas = resumir_problemas(r.detalle)

    assert any("vencido" in p for p in problemas)
    assert not any("SSL" in p or "CERTIFICATE" in p for p in problemas), (
        "the problems are shown to people as they are"
    )
    await auditor.cerrar()


@respx.mock
async def test_si_tampoco_carga_sin_verificar_es_web_caida(auditor: Auditor):
    ruta = respx.get("https://muerto.com.ar")
    ruta.side_effect = [
        _error_ssl("certificate has expired"),
        httpx.ConnectError("connection refused"),
    ]

    r = await auditor.auditar("https://muerto.com.ar", "011 15-3456-7890")

    assert r.diagnostico is Diagnostico.WEB_CAIDA
    assert r.detalle["responde"] is False
    await auditor.cerrar()


@respx.mock
async def test_una_web_sana_no_se_marca(auditor: Auditor):
    respx.get("https://olimpo.com.ar").mock(return_value=httpx.Response(200, html=WEB_SANA))
    r = await auditor.auditar("https://olimpo.com.ar", "011 15-3456-7890")
    assert not r.detalle.get("cert_invalido")
    assert r.diagnostico is Diagnostico.WEB_OK
    await auditor.cerrar()
