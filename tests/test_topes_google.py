"""Google request caps, editable from the panel's settings page.

The caps protect the owner's card: past 1,000 requests a month Google starts
charging. Raising them is allowed, but crossing the free tier needs an explicit
"yes, I know it costs money".
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter.config import get_config
from leadhunter.models import Ajuste, Base
from leadhunter.web.app import crear_app


@pytest.fixture
def cliente(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    with TestClient(crear_app()) as c:
        yield c


def _ajustes() -> dict[str, str]:
    with db.sesion() as s:
        return {a.clave: a.valor for a in s.query(Ajuste)}


def test_sin_cambios_rigen_los_topes_del_env(cliente):
    from leadhunter.cuota import topes_google

    c = get_config()
    assert topes_google() == (c.google_cuota_diaria, c.google_cuota_mensual)
    d = cliente.get("/api/config/google").json()
    assert (d["diario"], d["mensual"]) == (c.google_cuota_diaria, c.google_cuota_mensual)
    assert d["gratis_por_mes"] == 1000


def test_se_puede_gastar_todo_lo_gratis_en_un_dia(cliente):
    from leadhunter.cuota import topes_google
    from leadhunter.prospeccion.barrido import uso_de_google

    r = cliente.post("/api/config/google", json={"diario": 1000, "mensual": 1000})

    assert r.status_code == 200
    assert topes_google() == (1000, 1000)
    uso = uso_de_google()
    assert uso["hoy"]["tope"] == 1000
    assert uso["mes"]["tope"] == 1000
    assert cliente.get("/api/config/google").json()["diario"] == 1000


def test_el_barrido_respeta_el_tope_guardado(cliente):
    from leadhunter.prospeccion.google_places import ProveedorGooglePlaces

    cliente.post("/api/config/google", json={"diario": 700, "mensual": 800})

    proveedor = ProveedorGooglePlaces(api_key="clave-de-prueba")
    assert proveedor._cuota.cuota_diaria == 700
    assert proveedor._cuota.cuota_mensual == 800


def test_pasar_lo_gratis_sin_aceptar_el_cobro_no_se_guarda(cliente):
    r = cliente.post("/api/config/google", json={"diario": 500, "mensual": 3000})

    assert r.status_code == 400
    assert "1.000" in r.json()["detail"]
    assert "cobr" in r.json()["detail"]
    assert "google_cuota_mensual" not in _ajustes()


def test_pasar_lo_gratis_aceptando_el_cobro_se_guarda(cliente):
    from leadhunter.cuota import topes_google

    r = cliente.post(
        "/api/config/google", json={"diario": 3000, "mensual": 3000, "acepto_cobro": True}
    )

    assert r.status_code == 200
    assert topes_google() == (3000, 3000)
    assert cliente.get("/api/config/google").json()["paga"] is True


@pytest.mark.parametrize(
    "cuerpo",
    [
        {"diario": 900, "mensual": 500},  # a day cannot allow more than its month
        {"diario": 0, "mensual": 500},
        {"diario": -5, "mensual": 500},
    ],
)
def test_topes_imposibles_no_se_guardan(cliente, cuerpo):
    r = cliente.post("/api/config/google", json=cuerpo)

    assert r.status_code == 400
    assert _ajustes() == {}


def test_volver_a_lo_recomendado_borra_los_topes_propios(cliente):
    from leadhunter.cuota import topes_google

    cliente.post("/api/config/google", json={"diario": 1000, "mensual": 1000})
    r = cliente.delete("/api/config/google")

    assert r.status_code == 200
    c = get_config()
    assert topes_google() == (c.google_cuota_diaria, c.google_cuota_mensual)


def test_la_configuracion_es_un_cartel_que_abre_el_engranaje(cliente):
    """Not a page: a dialog over the tabs, opened by the gear and, once, on the
    first visit."""
    html = cliente.get("/").text
    assert 'id="config" class="velo"' in html
    assert 'onclick="abrirConfig()"' in html
    assert 'id="cfgDiario"' in html
    assert 'id="cfgMensual"' in html
    assert "1.000 pedidos gratis por mes" in html
    assert ">Importante<" in html
    # A reference from a real base: 768 requests brought 2,179 businesses.
    assert "unos 2.500 negocios" in html
    assert "if (!localStorage.getItem(CONFIG_VISTA)) abrirConfig();" in html
    assert "configuracion:" not in html


@pytest.mark.parametrize(
    "cuerpo",
    [
        {"diario": True, "mensual": 100},
        {"diario": 500, "mensual": 3000, "acepto_cobro": "yes"},
        {"diario": 500, "mensual": 3000, "acepto_cobro": 1},
    ],
)
def test_solo_se_aceptan_numeros_y_un_si_explicito(cliente, cuerpo):
    """Accepting the charge takes a real `true`, never a value that looks like one."""
    r = cliente.post("/api/config/google", json=cuerpo)

    assert r.status_code == 422
    assert _ajustes() == {}


def test_un_tope_guardado_a_mano_nunca_pasa_los_limites(cliente):
    from leadhunter.cuota import TOPE_MAXIMO, topes_google

    db.set_ajuste("google_cuota_diaria", "99999999")
    db.set_ajuste("google_cuota_mensual", "500")

    assert topes_google() == (500, 500)
    db.set_ajuste("google_cuota_mensual", "99999999")
    assert topes_google() == (TOPE_MAXIMO, TOPE_MAXIMO)
