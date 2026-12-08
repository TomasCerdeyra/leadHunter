"""Tests de la validación de direcciones de email (dato del prospecto)."""

import pytest

from leadhunter.emails import (
    es_dominio_propio,
    es_email_util,
    normalizar_email,
)

# --- Direcciones ----------------------------------------------------------


@pytest.mark.parametrize(
    "crudo,esperado",
    [
        ("  Juan@Gmail.COM ", "juan@gmail.com"),
        ("mailto:info@olimpo.com.ar", "info@olimpo.com.ar"),
        ("Juan Pérez <juan@gmail.com>", "juan@gmail.com"),
        ("contacto@gym.com.ar?subject=hola", "contacto@gym.com.ar"),
        ("info@gym.com.ar.", "info@gym.com.ar"),
    ],
)
def test_normalizar_email(crudo: str, esperado: str):
    assert normalizar_email(crudo) == esperado


@pytest.mark.parametrize(
    "basura", ["", "no es un email", "arroba@", "@dominio.com", "sin punto@dominio", None]
)
def test_se_rechazan_las_direcciones_rotas(basura):
    assert normalizar_email(basura) is None


@pytest.mark.parametrize(
    "inutil",
    [
        "noreply@gimnasio.com",
        "no-reply@gimnasio.com",
        "postmaster@gimnasio.com",
        "tu@email.com",
        "example@example.com",
        "algo@sentry.wixpress.com",
    ],
)
def test_se_descartan_los_buzones_que_no_lee_nadie(inutil: str):
    assert not es_email_util(inutil)


@pytest.mark.parametrize(
    "util",
    ["gimnasio.olimpo.lp@gmail.com", "contacto@olimpo.com.ar", "estetica.lucia.sp@hotmail.com"],
)
def test_los_emails_reales_pasan(util: str):
    """Los datos reales de Overture son Gmail y Hotmail del dueño, no info@."""
    assert es_email_util(util)


def test_se_distingue_dominio_propio_de_casilla_gratuita():
    assert es_dominio_propio("contacto@olimpo.com.ar")
    assert not es_dominio_propio("olimpo@gmail.com")
    assert not es_dominio_propio("olimpo@hotmail.com.ar")
