"""Zone sweep (S2 of odd/tasks/barrido-por-zona.md): the whole city, rubro afterwards.

Measured in San Pedro on 2026-12-02 (see docs/barrido-google.md): searching rubro by
rubro saw a fraction of the businesses, and a list of wanted types missed half of
the small ones (filed by Google as plain `store` or `service`). What worked:
Nearby Search per cell excluding junk by primary type, ranked by distance, and a
cell that returns the cap (20) split in 4 and searched again.

Everything runs against in-memory SQLite and respx: no network, no Supabase.
"""

import json
import math

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter import objetivos as objetivos_mod
from leadhunter.config import get_config
from leadhunter.cuota import ControlDeCuota
from leadhunter.models import Base, Lead
from leadhunter.objetivos import Objetivo
from leadhunter.prospeccion import barrido, google_places, motor, rubros
from leadhunter.prospeccion.base import Zona
from leadhunter.prospeccion.geo import dividir_en_celdas
from leadhunter.prospeccion.google_places import (
    ENDPOINT,
    ENDPOINT_CERCANOS,
    TIPOS_EXCLUIDOS_ZONA,
    ProveedorGooglePlaces,
)
from leadhunter.prospeccion.tipos_google import TABLA_A
from leadhunter.web import barrido as barrido_web
from leadhunter.web import crear_app

ZONA = Zona("Pueblo", -35.0, -58.0, -34.99, -57.99)
LADO = 300.0  # 4 x 4 = 16 cells over ZONA
CELDAS = dividir_en_celdas(ZONA, LADO)


@pytest.fixture
def base(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(objetivos_mod, "ARCHIVO", tmp_path / "objetivos.json")
    objetivos_mod.guardar([Objetivo(ciudad="Pueblo")])

    async def sin_geocoding(ciudad, pais="AR"):
        return Zona(ciudad, ZONA.lat_min, ZONA.lon_min, ZONA.lat_max, ZONA.lon_max)

    monkeypatch.setattr(motor, "geocodificar", sin_geocoding)
    chico = {k: rubros.RUBROS[k] for k in ("carniceria", "almacen")}
    monkeypatch.setattr(rubros, "RUBROS", chico)

    c = get_config()
    monkeypatch.setattr(c, "google_maps_api_key", "clave-de-prueba")
    monkeypatch.setattr(c, "google_cuota_diaria", 1000)
    monkeypatch.setattr(c, "google_cuota_mensual", 900)

    def crear(cual=None, limite_requests=None):
        p = ProveedorGooglePlaces(
            api_key="clave-de-prueba", lado_celda_m=LADO, limite_requests=limite_requests
        )
        p._cuota = ControlDeCuota("google", 1000, limite_corrida=limite_requests, cuota_mensual=900)
        return p

    monkeypatch.setattr(motor, "crear_proveedor", crear)
    return engine


def _circulo(llamada) -> dict:
    return json.loads(llamada.request.content)["locationRestriction"]["circle"]


def _centro(llamada) -> tuple[float, float]:
    c = _circulo(llamada)["center"]
    return round(c["latitude"], 7), round(c["longitude"], 7)


def _centro_de(celda: Zona) -> tuple[float, float]:
    return (
        round((celda.lat_min + celda.lat_max) / 2, 7),
        round((celda.lon_min + celda.lon_max) / 2, 7),
    )


def _lugar(pid, lat, lon, tipo="store", nombre=None, tipos=None):
    return {
        "id": pid,
        "displayName": {"text": nombre or pid},
        **({"types": tipos} if tipos else {}),
        "internationalPhoneNumber": "+54 221 1",
        "primaryType": tipo,
        "location": {"latitude": lat, "longitude": lon},
    }


def _uno_por_celda(request: httpx.Request) -> httpx.Response:
    """One business at the circle's center, plus one far outside the city."""
    c = json.loads(request.content)["locationRestriction"]["circle"]["center"]
    lat, lon = c["latitude"], c["longitude"]
    return httpx.Response(
        200,
        json={
            "places": [
                _lugar(f"p@{lat:.6f},{lon:.6f}", lat, lon),
                _lugar("lejos", -10.0, -10.0),
            ]
        },
    )


def _pueblo() -> Objetivo:
    return next(o for o in objetivos_mod.cargar() if o.ciudad == "Pueblo")


# ------------------------------------------------------------- the request


def test_la_lista_de_excluidos_son_tipos_que_google_acepta():
    assert 0 < len(TIPOS_EXCLUIDOS_ZONA) <= 50
    assert not set(TIPOS_EXCLUIDOS_ZONA) - TABLA_A
    # The measured non-clients that took most of the slots.
    assert {"lodging", "school", "church", "bank", "park"} <= set(TIPOS_EXCLUIDOS_ZONA)


@pytest.mark.asyncio
@respx.mock
async def test_el_barrido_por_zona_usa_nearby_excluyendo_basura_por_distancia(base):
    texto = respx.post(ENDPOINT).mock(return_value=httpx.Response(200, json={"places": []}))
    cercanos = respx.post(ENDPOINT_CERCANOS).mock(side_effect=_uno_por_celda)

    r = await barrido.barrer_ciudad("Pueblo", 100, modo="zona")

    assert not texto.called
    assert cercanos.call_count == len(CELDAS)
    for llamada in cercanos.calls:
        cuerpo = json.loads(llamada.request.content)
        assert cuerpo["excludedPrimaryTypes"] == list(TIPOS_EXCLUIDOS_ZONA)
        assert cuerpo["rankPreference"] == "DISTANCE"
        assert cuerpo["maxResultCount"] == 20
        assert "includedTypes" not in cuerpo and "textQuery" not in cuerpo
        assert "nextPageToken" not in llamada.request.headers["X-Goog-FieldMask"]
    # Each circle covers its whole cell: radius = half the cell's diagonal.
    por_centro = {_centro_de(c): c for c in CELDAS}
    for llamada in cercanos.calls:
        celda = por_centro[_centro(llamada)]
        medio_diagonal = (
            math.hypot(
                (celda.lat_max - celda.lat_min) * 111_320,
                (celda.lon_max - celda.lon_min) * 111_320 * math.cos(math.radians(celda.lat_min)),
            )
            / 2
        )
        assert _circulo(llamada)["radius"] >= medio_diagonal * 0.99
    # Only what is inside the cell is kept: the far one never becomes a lead.
    assert r.nuevos == len(CELDAS)
    with db.sesion() as s:
        assert "lejos" not in set(s.scalars(select(Lead.place_id)))


@pytest.mark.asyncio
@respx.mock
async def test_el_barrido_por_zona_empieza_por_el_centro(base):
    cercanos = respx.post(ENDPOINT_CERCANOS).mock(side_effect=_uno_por_celda)

    await barrido.barrer_ciudad("Pueblo", 100, modo="zona")

    lat0, lon0 = (ZONA.lat_min + ZONA.lat_max) / 2, (ZONA.lon_min + ZONA.lon_max) / 2
    distancias = [math.hypot(lat - lat0, lon - lon0) for lat, lon in map(_centro, cercanos.calls)]
    assert distancias == sorted(distancias)


# ------------------------------------------------------------ saturation


@pytest.mark.asyncio
@respx.mock
async def test_una_celda_que_llega_al_tope_se_parte_en_4_antes_de_seguir(base):
    primera: list[tuple[float, float]] = []

    def responder(request):
        c = json.loads(request.content)["locationRestriction"]["circle"]["center"]
        lat, lon = c["latitude"], c["longitude"]
        if not primera:
            primera.append((round(lat, 7), round(lon, 7)))
            return httpx.Response(
                200, json={"places": [_lugar(f"lleno{i}", lat, lon) for i in range(20)]}
            )
        return _uno_por_celda(request)

    cercanos = respx.post(ENDPOINT_CERCANOS).mock(side_effect=responder)

    await barrido.barrer_ciudad("Pueblo", 100, modo="zona")

    saturada = next(c for c in CELDAS if _centro_de(c) == primera[0])
    hijas = {_centro_de(h) for h in google_places.subdividir(saturada)}
    assert cercanos.call_count == len(CELDAS) + 4
    assert {_centro(c) for c in cercanos.calls[1:5]} == hijas
    assert all(
        _circulo(c)["radius"] < _circulo(cercanos.calls[0])["radius"] for c in cercanos.calls[1:5]
    )


@pytest.mark.asyncio
@respx.mock
async def test_una_celda_del_tamanio_minimo_no_se_parte_mas(base, monkeypatch):
    monkeypatch.setattr(google_places, "LADO_MINIMO_ZONA_M", 1000.0)

    def lleno(request):
        c = json.loads(request.content)["locationRestriction"]["circle"]["center"]
        lat, lon = c["latitude"], c["longitude"]
        return httpx.Response(
            200, json={"places": [_lugar(f"{lat:.6f},{lon:.6f}#{i}", lat, lon) for i in range(20)]}
        )

    cercanos = respx.post(ENDPOINT_CERCANOS).mock(side_effect=lleno)

    r = await barrido.barrer_ciudad("Pueblo", 100, modo="zona")

    assert cercanos.call_count == len(CELDAS)
    assert _pueblo().zona_pendiente == []
    assert r.completo


# ------------------------------------------------------------------ rubro


@pytest.mark.asyncio
@respx.mock
async def test_el_rubro_sale_del_tipo_de_google(base):
    tipos = iter(["butcher_shop", "convenience_store", "hair_salon", None])

    def responder(request):
        c = json.loads(request.content)["locationRestriction"]["circle"]["center"]
        lat, lon = c["latitude"], c["longitude"]
        tipo = next(tipos, "store")
        return httpx.Response(
            200, json={"places": [_lugar(f"{tipo}@{lat:.6f}", lat, lon, tipo=tipo)]}
        )

    respx.post(ENDPOINT_CERCANOS).mock(side_effect=responder)

    await barrido.barrer_ciudad("Pueblo", 4, modo="zona")

    with db.sesion() as s:
        rubro_de = {l.place_id.split("@")[0]: l.rubro for l in s.scalars(select(Lead))}
    assert rubro_de == {
        "butcher_shop": "carniceria",  # the rubro's tipo_google
        "convenience_store": "almacen",  # one of the rubro's categories
        "hair_salon": "hair_salon",  # not in the catalog: the type itself
        "None": "otro",
    }


@pytest.mark.asyncio
@respx.mock
async def test_un_tipo_generico_toma_el_rubro_de_otro_tipo_o_del_nombre(base):
    lugares = [
        # A specific type in `types` beats the generic primary type.
        dict(tipo="store", tipos=["store", "butcher_shop"], nombre="Lo de Juan"),
        # No specific type: the name decides, accents and case ignored.
        dict(tipo="food_store", tipos=["food_store", "food"], nombre="Pollería Nancy"),
        dict(tipo="service", nombre="Movisanpedro Reparacion de Celulares"),
        dict(tipo="point_of_interest", nombre="Escuela Nº 4 Domingo French"),
        dict(tipo=None, nombre="Maxikiosco El Chiquito"),
        # Nothing to go on: the generic type stays.
        dict(tipo="store", nombre="Casa Botta"),
    ]
    enviados = iter([lugares])

    def responder(request):
        c = json.loads(request.content)["locationRestriction"]["circle"]["center"]
        lat, lon = c["latitude"], c["longitude"]
        # All of them in the first cell searched, a few meters apart.
        return httpx.Response(
            200,
            json={
                "places": [
                    _lugar(f"p{i}@{lat:.6f}", lat + i * 1e-5, lon, **datos)
                    for i, datos in enumerate(next(enviados, []))
                ]
            },
        )

    respx.post(ENDPOINT_CERCANOS).mock(side_effect=responder)

    await barrido.barrer_ciudad("Pueblo", 9, modo="zona")

    with db.sesion() as s:
        rubro_de = {l.nombre: l.rubro for l in s.scalars(select(Lead))}
    assert rubro_de == {
        "Lo de Juan": "carniceria",
        "Pollería Nancy": "carniceria",
        "Movisanpedro Reparacion de Celulares": "celulares",
        "Escuela Nº 4 Domingo French": "school",
        "Maxikiosco El Chiquito": "almacen",
        "Casa Botta": "store",
    }


def test_los_rubros_por_nombre_son_del_catalogo_o_tipos_de_google():
    from leadhunter.prospeccion.clasificador import RUBROS_POR_NOMBRE
    from leadhunter.prospeccion.rubros import RUBROS
    from leadhunter.prospeccion.tipos_google import TABLA_A

    invalidos = {r for _, r in RUBROS_POR_NOMBRE if r not in RUBROS and r not in TABLA_A}
    assert invalidos == set()


# ---------------------------------------------------- budget and resume


@pytest.mark.asyncio
@respx.mock
async def test_el_presupuesto_corta_y_retomar_sigue_sin_pagar_dos_veces(base):
    cercanos = respx.post(ENDPOINT_CERCANOS).mock(side_effect=_uno_por_celda)

    r1 = await barrido.barrer_ciudad("Pueblo", 5, modo="zona")

    assert cercanos.call_count == 5
    assert not r1.completo
    assert len(_pueblo().zona_pendiente) == len(CELDAS) - 5
    assert _pueblo().ultimo_modo == "zona"
    primeras = {_centro(c) for c in cercanos.calls}

    r2 = await barrido.barrer_ciudad("Pueblo", 100, modo="zona")

    segundas = {_centro(c) for c in cercanos.calls[5:]}
    assert len(segundas) == len(CELDAS) - 5
    assert not primeras & segundas
    assert r2.completo
    assert _pueblo().zona_pendiente == []

    r3 = await barrido.barrer_ciudad("Pueblo", 100, modo="zona")

    assert cercanos.call_count == len(CELDAS)
    assert r3.completo and r3.requests == 0

    objetivos_mod.reiniciar_progreso("Pueblo")
    assert _pueblo().zona_pendiente is None
    await barrido.barrer_ciudad("Pueblo", 2, modo="zona")
    assert cercanos.call_count == len(CELDAS) + 2


@pytest.mark.asyncio
@respx.mock
async def test_un_barrido_cortado_dice_cuantas_zonas_faltan_sin_parentesis_dobles(base):
    """S11.8: the parts are called zonas; the cut reason reads as a sentence."""
    respx.post(ENDPOINT_CERCANOS).mock(side_effect=_uno_por_celda)

    r = await barrido.barrer_ciudad("Pueblo", 5, modo="zona")

    assert f"Quedan {len(CELDAS) - 5} zonas por barrer" in r.mensaje
    assert "celda" not in r.mensaje and "requests" not in r.mensaje
    assert "((" not in r.mensaje and "))" not in r.mensaje and ".)" not in r.mensaje


@pytest.mark.asyncio
@respx.mock
async def test_el_barrido_por_rubro_sigue_usando_text_search(base):
    texto = respx.post(ENDPOINT).mock(return_value=httpx.Response(200, json={"places": []}))
    cercanos = respx.post(ENDPOINT_CERCANOS).mock(side_effect=_uno_por_celda)

    await barrido.barrer_ciudad("Pueblo", 100, rubros=["carniceria"])

    assert texto.call_count == len(CELDAS)
    assert not cercanos.called
    assert _pueblo().zona_pendiente is None


# ----------------------------------------------------------------- the API


@pytest.fixture
def cliente(base, monkeypatch):
    monkeypatch.setattr(barrido_web, "BARRIDO", barrido_web.nuevo_registro())
    with TestClient(crear_app()) as c:
        yield c


@pytest.mark.parametrize(
    "extra",
    [
        {"rubros": ["carniceria"]},
        {"incluir_sin_local": True},
        {"calificacion_minima": 4},
        {"niveles_precio": ["PRICE_LEVEL_INEXPENSIVE"]},
        {"abierto_ahora": True},
        {"tipo_estricto": True},
    ],
)
@respx.mock
def test_el_barrido_por_zona_rechaza_rubros_y_filtros(cliente, extra):
    cercanos = respx.post(ENDPOINT_CERCANOS).mock(side_effect=_uno_por_celda)

    r = cliente.post(
        "/api/barrido", json={"ciudad": "Pueblo", "presupuesto": 5, "modo": "zona", **extra}
    )

    assert r.status_code == 400
    assert "zona" in r.json()["detail"]
    assert not cercanos.called


def test_un_modo_desconocido_se_rechaza(cliente):
    r = cliente.post("/api/barrido", json={"ciudad": "Pueblo", "presupuesto": 5, "modo": "todo"})

    assert r.status_code in (400, 422)


def test_una_zona_terminada_contesta_sin_largar_nada(cliente):
    objetivos_mod.guardar([Objetivo(ciudad="Pueblo", zona_pendiente=[])])

    r = cliente.post("/api/barrido", json={"ciudad": "Pueblo", "presupuesto": 5, "modo": "zona"})

    assert r.status_code == 200
    assert r.json()["lanzado"] is False
    assert "reiniciar" in r.json()["mensaje"]


def test_el_estado_dice_como_va_la_zona_de_cada_ciudad(cliente):
    objetivos_mod.guardar(
        [Objetivo(ciudad="Pueblo", zona_pendiente=[[0, 0, 1, 1]] * 3, ultimo_modo="zona")]
    )

    fila = cliente.get("/api/barrido").json()["ciudades"][0]

    assert fila["ultimo_modo"] == "zona"
    assert fila["zona"] == {"empezada": True, "terminada": False, "celdas_pendientes": 3}
    assert fila["pendientes"] == 1


# ------------------------------------------------------------- live map


@pytest.mark.asyncio
@respx.mock
async def test_el_barrido_por_zona_publica_la_celda_que_esta_mirando(base):
    """S4 of odd/tasks/mapa.md: the panel's map follows the sweep cell by cell."""
    from leadhunter.prospeccion import en_vivo

    cercanos = respx.post(ENDPOINT_CERCANOS).mock(side_effect=_uno_por_celda)
    vistos: list[dict] = []

    await barrido.barrer_ciudad(
        "Pueblo", 100, informar=lambda _texto: vistos.append(en_vivo.estado()), modo="zona"
    )

    # While it runs: the cell being searched is the one Google is asked about,
    # and the searched ones pile up while the pending ones shrink.
    assert [_centro_de(Zona("", *v["actual"])) for v in vistos] == list(
        map(_centro, cercanos.calls)
    )
    assert [len(v["hechas"]) for v in vistos] == list(range(len(CELDAS)))
    assert [len(v["pendientes"]) for v in vistos] == list(range(len(CELDAS), 0, -1))
    assert all(
        v["ciudad"] == "Pueblo" and v["caja"] == [-35.0, -58.0, -34.99, -57.99] for v in vistos
    )

    final = en_vivo.estado()
    assert final["actual"] is None
    assert final["pendientes"] == []
    assert len(final["hechas"]) == len(CELDAS)


@pytest.mark.asyncio
@respx.mock
async def test_el_estado_del_barrido_trae_la_zona_en_vivo(base):
    respx.post(ENDPOINT_CERCANOS).mock(side_effect=_uno_por_celda)
    await barrido.barrer_ciudad("Pueblo", 100, modo="zona")

    with TestClient(crear_app()) as c:
        zona = c.get("/api/barrido/estado").json()["zona_en_vivo"]
        corrida = c.get("/api/barrido").json()["corrida"]

    assert zona["ciudad"] == "Pueblo"
    assert len(zona["hechas"]) == len(CELDAS)
    assert corrida["zona_en_vivo"] == zona


def test_un_barrido_rechazado_no_borra_el_mapa_del_que_corre(base, monkeypatch):
    """A second launch gets 409 and leaves the running sweep's live map alone."""
    from leadhunter.prospeccion import en_vivo

    en_vivo.publicar("Pueblo", [-35.0, -58.0, -34.99, -57.99], None, [], [])
    antes = en_vivo.estado()
    monkeypatch.setattr(barrido_web.BARRIDO, "largar", lambda accion, ctx: False)

    with TestClient(crear_app()) as c:
        r = c.post("/api/barrido", json={"ciudad": "Pueblo", "presupuesto": 5, "modo": "zona"})

    assert r.status_code == 409
    assert en_vivo.estado() == antes
