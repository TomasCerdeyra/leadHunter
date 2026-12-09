"""The country comes from the place: no PAIS to fill in to sweep anywhere."""

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter import objetivos as objetivos_mod
from leadhunter.auditoria.auditor import Auditor
from leadhunter.config import get_config
from leadhunter.models import Base
from leadhunter.objetivos import Objetivo
from leadhunter.prospeccion import barrido, geo, motor
from leadhunter.prospeccion.base import Zona
from leadhunter.prospeccion.geo import NOMINATIM, buscar_lugares, geocodificar
from leadhunter.prospeccion.google_places import ENDPOINT_CERCANOS
from leadhunter.web import barrido as barrido_web
from leadhunter.web import crear_app

ROSARIO_AR = {
    "name": "Rosario",
    "display_name": "Rosario, Municipio de Rosario, Departamento Rosario, Santa Fe, Argentina",
    "boundingbox": ["-33.03", "-32.86", "-60.79", "-60.61"],
    "address": {
        "city": "Rosario",
        "state": "Santa Fe",
        "country": "Argentina",
        "country_code": "ar",
    },
}
ROSARIO_UY = {
    "name": "Rosario",
    "display_name": "Rosario, Colonia, Uruguay",
    "boundingbox": ["-34.33", "-34.30", "-57.37", "-57.33"],
    "address": {
        "town": "Rosario",
        "state": "Colonia",
        "country": "Uruguay",
        "country_code": "uy",
    },
}


ESPERAS: list[float] = []


@pytest.fixture
def sin_pais(monkeypatch):
    monkeypatch.setenv("PAIS", "")
    get_config.cache_clear()
    geo._lugares_en_memoria.clear()
    monkeypatch.setattr(geo, "_ultimo_pedido", 0.0)
    monkeypatch.setattr(geo.asyncio, "sleep", _sin_espera)
    ESPERAS.clear()
    yield
    get_config.cache_clear()
    geo._lugares_en_memoria.clear()


async def _sin_espera(segundos):
    ESPERAS.append(segundos)


# ----------------------------------------------------------------- places


@respx.mock
async def test_buscar_un_lugar_da_las_opciones_con_su_pais(sin_pais):
    ruta = respx.get(NOMINATIM).mock(
        return_value=httpx.Response(200, json=[ROSARIO_AR, ROSARIO_UY])
    )

    lugares = await buscar_lugares("Rosario")

    assert [(lugar.nombre, lugar.pais) for lugar in lugares] == [
        ("Rosario, Santa Fe, Argentina", "AR"),
        ("Rosario, Colonia, Uruguay", "UY"),
    ]
    assert lugares[0].caja == (-33.03, -60.79, -32.86, -60.61)
    params = ruta.calls.last.request.url.params
    # No country set: the whole world is searched.
    assert "countrycodes" not in params
    # Only towns and cities: "Rosa" must not bring streets called Rosa.
    assert params["featureType"] == "settlement"


@respx.mock
async def test_un_barrio_se_muestra_con_su_nombre_y_la_ciudad_donde_esta(sin_pais):
    """The name shown is the place's own: a San Pedro neighbourhood inside
    Isidro Casanova is not shown as "Isidro Casanova"."""
    barrio = {
        "name": "San Pedro",
        "boundingbox": ["-34.71", "-34.70", "-58.59", "-58.58"],
        "address": {
            "quarter": "San Pedro",
            "city": "Isidro Casanova",
            "state": "Buenos Aires",
            "country": "Argentina",
            "country_code": "ar",
        },
    }
    respx.get(NOMINATIM).mock(return_value=httpx.Response(200, json=[barrio]))

    (lugar,) = await buscar_lugares("San Pedro")

    assert lugar.nombre == "San Pedro, Isidro Casanova, Buenos Aires, Argentina"


@respx.mock
async def test_la_primera_busqueda_no_espera_y_la_siguiente_respeta_el_segundo(sin_pais):
    """Nominatim asks for one request per second: the wait goes before the
    next request, not before answering this one."""
    respx.get(NOMINATIM).mock(return_value=httpx.Response(200, json=[ROSARIO_AR]))

    await buscar_lugares("Rosario")
    assert ESPERAS == []

    await buscar_lugares("Pergamino")
    assert len(ESPERAS) == 1 and 0 < ESPERAS[0] <= 1.0


@respx.mock
async def test_con_pais_en_la_configuracion_se_busca_solo_ahi(sin_pais, monkeypatch):
    monkeypatch.setenv("PAIS", "AR")
    get_config.cache_clear()
    ruta = respx.get(NOMINATIM).mock(return_value=httpx.Response(200, json=[ROSARIO_AR]))

    await buscar_lugares("Rosario")

    assert ruta.calls.last.request.url.params["countrycodes"] == "ar"


@respx.mock
async def test_geocodificar_devuelve_la_zona_con_su_pais(sin_pais):
    respx.get(NOMINATIM).mock(return_value=httpx.Response(200, json=[ROSARIO_UY]))

    zona = await geocodificar("Rosario, Colonia", "")

    assert zona.pais == "UY"
    assert (zona.lat_min, zona.lon_min, zona.lat_max, zona.lon_max) == (
        -34.33,
        -57.37,
        -34.30,
        -57.33,
    )


# ------------------------------------------------------------------ panel


@pytest.fixture
def base(tmp_path, monkeypatch, sin_pais):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(objetivos_mod, "ARCHIVO", tmp_path / "objetivos.json")
    objetivos_mod.guardar([])
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "clave-de-prueba")
    get_config.cache_clear()
    yield
    get_config.cache_clear()


@pytest.fixture
def cliente(base):
    with TestClient(crear_app()) as c:
        yield c


@respx.mock
def test_el_panel_muestra_las_opciones_de_un_lugar(cliente):
    ruta = respx.get(NOMINATIM).mock(
        return_value=httpx.Response(200, json=[ROSARIO_AR, ROSARIO_UY])
    )

    primera = cliente.get("/api/lugares", params={"q": "Rosario"}).json()
    segunda = cliente.get("/api/lugares", params={"q": "  rosario "}).json()

    assert [o["nombre"] for o in primera["lugares"]] == [
        "Rosario, Santa Fe, Argentina",
        "Rosario, Colonia, Uruguay",
    ]
    assert primera["lugares"][1]["pais"] == "UY"
    assert segunda == primera
    # Nominatim's usage policy: the same search is not asked twice.
    assert ruta.call_count == 1


def test_una_busqueda_vacia_no_consulta_nada(cliente):
    assert cliente.get("/api/lugares", params={"q": " "}).json() == {"lugares": []}


@respx.mock
async def test_barrer_el_lugar_elegido_usa_su_pais_y_su_caja(base, monkeypatch):
    """The place picked in the panel is the one swept: no second geocoding,
    and Google is asked in that country."""

    async def no_geocodificar(*_args, **_kwargs):
        raise AssertionError("the picked place must not be geocoded again")

    monkeypatch.setattr(motor, "geocodificar", no_geocodificar)
    google = respx.post(ENDPOINT_CERCANOS).mock(
        return_value=httpx.Response(200, json={"places": []})
    )

    objetivos_mod.asegurar(
        "Rosario, Colonia, Uruguay", pais="UY", caja=(-34.33, -57.37, -34.30, -57.33)
    )
    await barrido.barrer_ciudad("Rosario, Colonia, Uruguay", 1, modo="zona")

    guardado = objetivos_mod.buscar(objetivos_mod.cargar(), "Rosario, Colonia, Uruguay")
    assert guardado.pais == "UY"
    assert guardado.caja == [-34.33, -57.37, -34.30, -57.33]
    import json

    cuerpo = json.loads(google.calls.last.request.content)
    assert cuerpo["regionCode"] == "UY"


@respx.mock
def test_el_panel_guarda_el_lugar_elegido(cliente, monkeypatch):
    lanzados = []

    async def barrer(ciudad, presupuesto, **kwargs):
        lanzados.append(ciudad)
        return barrido.ResultadoBarrido(ciudad=ciudad)

    monkeypatch.setattr(barrido, "barrer_ciudad", barrer)
    monkeypatch.setattr(barrido_web.barrido, "barrer_ciudad", barrer)

    r = cliente.post(
        "/api/barrido",
        json={
            "ciudad": "Rosario",
            "presupuesto": 1,
            "modo": "zona",
            "lugar": {
                "nombre": "Rosario, Colonia, Uruguay",
                "pais": "UY",
                "caja": [-34.33, -57.37, -34.30, -57.33],
            },
        },
    )

    assert r.status_code == 202, r.text
    assert r.json()["ciudad"] == "Rosario, Colonia, Uruguay"
    guardado = objetivos_mod.buscar(objetivos_mod.cargar(), "Rosario, Colonia, Uruguay")
    assert (guardado.pais, guardado.caja) == ("UY", [-34.33, -57.37, -34.30, -57.33])


def test_un_lugar_con_una_caja_rota_se_rechaza(cliente):
    r = cliente.post(
        "/api/barrido",
        json={
            "ciudad": "Rosario",
            "presupuesto": 1,
            "modo": "zona",
            "lugar": {"nombre": "Rosario", "pais": "UY", "caja": [-34.3, -57.3, -95.0, 10.0]},
        },
    )
    assert r.status_code == 422


async def test_una_ciudad_ya_barrida_sin_pais_se_sigue_buscando_en_argentina(base, monkeypatch):
    """Cities swept before this change were found in Argentina: they keep
    being looked up there, and the place found is saved for next time."""
    pedidos = []

    async def geocodificar_falso(ciudad, pais=""):
        pedidos.append(pais)
        return Zona(ciudad, -33.7, -59.7, -33.6, -59.6, pais="AR")

    monkeypatch.setattr(motor, "geocodificar", geocodificar_falso)
    objetivos_mod.guardar(
        [Objetivo(ciudad="San Pedro, Buenos Aires", ultima_corrida="2026-12-01", zona_pendiente=[])]
    )
    monkeypatch.setattr(barrido, "zona_terminada", lambda _c: False)

    with respx.mock:
        respx.post(ENDPOINT_CERCANOS).mock(return_value=httpx.Response(200, json={"places": []}))
        await barrido.barrer_ciudad("San Pedro, Buenos Aires", 1, modo="zona")

    assert pedidos == ["AR"]
    guardado = objetivos_mod.cargar()[0]
    assert (guardado.pais, guardado.caja) == ("AR", [-33.7, -59.7, -33.6, -59.6])


# ----------------------------------------------------------------- phones


@respx.mock
async def test_los_telefonos_de_la_web_se_leen_con_el_pais_del_negocio():
    """A Uruguayan business: the national number on its site is read as
    Uruguayan, because its Google phone says +598."""
    html = (
        "<html><head><title>Panadería</title></head><body>"
        + "<p>Panadería de barrio con pan casero todos los días.</p>" * 30
        + "<p>Llamanos: 099 123 456</p></body></html>"
    )
    respx.get("https://panaderia.example/").mock(return_value=httpx.Response(200, text=html))
    respx.get(url__regex=r"https://panaderia\.example/.+").mock(return_value=httpx.Response(404))

    auditor = Auditor(pais="AR")
    try:
        r = await auditor.auditar("https://panaderia.example/", "+598 4552 1234")
    finally:
        await auditor.cerrar()

    assert "+59899123456" in r.detalle["telefonos_web"]
