"""The country to search in, chosen from the settings dialog.

Empty means every country: the panel lists the matches of each. Choosing one
narrows the search to it, so the options are fewer and come back faster. Like
the Google caps, what the panel saves wins over the `.env`.
"""

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter.config import get_config
from leadhunter.models import Base
from leadhunter.prospeccion import geo
from leadhunter.prospeccion.geo import NOMINATIM
from leadhunter.web.app import crear_app


@pytest.fixture
def cliente(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setenv("PAIS", "")
    get_config.cache_clear()
    geo._lugares_en_memoria.clear()
    monkeypatch.setattr(geo, "_ultimo_pedido", 0.0)

    async def sin_espera(_segundos):
        return None

    monkeypatch.setattr(geo.asyncio, "sleep", sin_espera)
    with TestClient(crear_app()) as c:
        yield c
    get_config.cache_clear()
    geo._lugares_en_memoria.clear()


def _pais_buscado(cliente) -> str | None:
    ruta = respx.get(NOMINATIM).mock(return_value=httpx.Response(200, json=[]))
    geo._lugares_en_memoria.clear()
    cliente.get("/api/lugares", params={"q": "Rosario"})
    return ruta.calls.last.request.url.params.get("countrycodes")


def test_sin_elegir_nada_rige_el_env(cliente):
    d = cliente.get("/api/config/pais").json()
    assert d["pais"] == ""
    assert d["desde_panel"] is False
    assert "AR" in d["paises"] and "UY" in d["paises"]


@respx.mock
def test_elegir_un_pais_acota_la_busqueda_a_ese_pais(cliente):
    assert _pais_buscado(cliente) is None  # every country

    r = cliente.post("/api/config/pais", json={"pais": "uy"})

    assert r.status_code == 200
    assert r.json()["pais"] == "UY"
    assert _pais_buscado(cliente) == "uy"


@respx.mock
def test_el_panel_gana_sobre_el_env_y_todos_tambien_se_puede_elegir(cliente, monkeypatch):
    monkeypatch.setenv("PAIS", "AR")
    get_config.cache_clear()
    assert _pais_buscado(cliente) == "ar"

    # "Every country" chosen in the panel wins over PAIS=AR.
    cliente.post("/api/config/pais", json={"pais": ""})
    assert cliente.get("/api/config/pais").json()["pais"] == ""
    assert _pais_buscado(cliente) is None

    # Forgetting the choice brings the .env back.
    d = cliente.delete("/api/config/pais").json()
    assert (d["pais"], d["desde_panel"]) == ("AR", False)
    assert _pais_buscado(cliente) == "ar"


@pytest.mark.parametrize("pais", ["XX", "Argentina", "A", 54])
def test_un_pais_que_no_existe_no_se_guarda(cliente, pais):
    r = cliente.post("/api/config/pais", json={"pais": pais})
    assert r.status_code in (400, 422)
    assert cliente.get("/api/config/pais").json()["desde_panel"] is False


def test_el_cartel_tiene_el_pais(cliente):
    html = cliente.get("/").text
    assert 'id="cfgPais"' in html
    assert "Todos los países" in html
