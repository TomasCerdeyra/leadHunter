"""A Google sweep is launched by hand: one city, a request budget, optional rubros.

The owner decides where the month's requests go. A sweep stops at the budget
(or at the daily/monthly cap), saves where it stopped, and a later sweep of the
same city resumes there without paying twice for finished (rubro, cell) pairs.

Everything runs against in-memory SQLite and respx: no network, no Supabase.
"""

import json
from datetime import date

import httpx
import pytest
import respx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter import objetivos as objetivos_mod
from leadhunter.config import get_config
from leadhunter.cuota import ControlDeCuota
from leadhunter.models import Base, UsoApi
from leadhunter.objetivos import Objetivo
from leadhunter.prospeccion import barrido, motor, rubros
from leadhunter.prospeccion.base import Zona
from leadhunter.prospeccion.geo import dividir_en_celdas
from leadhunter.prospeccion.google_places import ENDPOINT, ProveedorGooglePlaces

ZONA = Zona("Pueblo", -35.0, -58.0, -34.99, -57.99)
LADO = 300.0  # 4 x 4 = 16 cells over ZONA
CELDAS = dividir_en_celdas(ZONA, LADO)
CONSULTA = {"carniceria": "carnicerías", "almacen": "almacenes y despensas"}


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


def _responder(request: httpx.Request) -> httpx.Response:
    cuerpo = json.loads(request.content)
    lat, lon = _centro_del_cuerpo(cuerpo)
    pid = f"{cuerpo['textQuery']}@{lat:.5f},{lon:.5f}"
    return httpx.Response(
        200,
        json={
            "places": [
                {"id": pid, "displayName": {"text": pid}, "internationalPhoneNumber": "+54 221 1"}
            ]
        },
    )


def _consultas(ruta) -> list[str]:
    return [json.loads(c.request.content)["textQuery"] for c in ruta.calls]


def _centro_del_cuerpo(cuerpo: dict) -> tuple[float, float]:
    """Center of the cell a request is restricted to."""
    r = cuerpo["locationRestriction"]["rectangle"]
    return (
        (r["low"]["latitude"] + r["high"]["latitude"]) / 2,
        (r["low"]["longitude"] + r["high"]["longitude"]) / 2,
    )


def _centro(llamada) -> tuple[float, float]:
    return _centro_del_cuerpo(json.loads(llamada.request.content))


def _pueblo() -> Objetivo:
    return next(o for o in objetivos_mod.cargar() if o.ciudad == "Pueblo")


def _usar_del_mes(n: int) -> None:
    with db.sesion() as s:
        s.add(UsoApi(fecha=date.today().isoformat(), proveedor="google", requests=n))


# ----------------------------------------------------------------- budget


@pytest.mark.asyncio
@respx.mock
async def test_el_presupuesto_corta_el_barrido_y_guarda_donde_quedo(base):
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder)

    r = await barrido.barrer_ciudad("Pueblo", presupuesto=5, rubros=["carniceria"])

    assert ruta.call_count == 5
    assert r.requests == 5
    assert r.nuevos == 5
    pueblo = _pueblo()
    assert pueblo.en_curso == {"carniceria": 5}
    assert pueblo.rubros_completos == []
    assert pueblo.celdas == len(CELDAS)
    assert pueblo.leads_totales == 5
    assert not r.completo


@pytest.mark.asyncio
@respx.mock
async def test_retomar_no_repite_pares_terminados_y_sigue_en_la_celda_guardada(base):
    objetivos_mod.guardar(
        [Objetivo(ciudad="Pueblo", rubros_completos=["almacen"], en_curso={"carniceria": 10})]
    )
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder)

    r = await barrido.barrer_ciudad("Pueblo", presupuesto=100)

    assert ruta.call_count == len(CELDAS) - 10
    assert set(_consultas(ruta)) == {CONSULTA["carniceria"]}
    assert _centro(ruta.calls[0]) == pytest.approx(CELDAS[10].centro)
    pueblo = _pueblo()
    assert sorted(pueblo.rubros_completos) == ["almacen", "carniceria"]
    assert pueblo.en_curso == {}
    assert r.completo


# ---------------------------------------------------------------- rubros


@pytest.mark.asyncio
@respx.mock
async def test_la_seleccion_de_rubros_solo_consulta_esos(base):
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder)

    await barrido.barrer_ciudad("Pueblo", presupuesto=100, rubros=["almacen"])

    assert set(_consultas(ruta)) == {CONSULTA["almacen"]}
    assert ruta.call_count == len(CELDAS)
    assert _pueblo().rubros_completos == ["almacen"]

    # Already-finished rubros are skipped inside a wider selection.
    antes = ruta.call_count
    await barrido.barrer_ciudad("Pueblo", presupuesto=100, rubros=["almacen", "carniceria"])
    assert set(_consultas(ruta)[antes:]) == {CONSULTA["carniceria"]}


@pytest.mark.asyncio
@respx.mock
async def test_una_seleccion_ya_barrida_vuelve_enseguida_sin_pedidos(base):
    objetivos_mod.guardar([Objetivo(ciudad="Pueblo", rubros_completos=["almacen"])])
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder)

    r = await barrido.barrer_ciudad("Pueblo", presupuesto=100, rubros=["almacen"])

    assert ruta.call_count == 0
    assert r.requests == 0
    assert r.completo
    assert "ya" in r.mensaje.lower() and "barrid" in r.mensaje.lower()


@pytest.mark.asyncio
@respx.mock
async def test_sin_rubros_elegidos_se_barre_el_catalogo_entero(base):
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder)

    r = await barrido.barrer_ciudad("Pueblo", presupuesto=100, rubros=[])

    assert set(_consultas(ruta)) == set(CONSULTA.values())
    assert ruta.call_count == 2 * len(CELDAS)
    assert sorted(_pueblo().rubros_completos) == ["almacen", "carniceria"]
    assert r.completo


def test_un_rubro_que_no_existe_se_rechaza(base):
    with pytest.raises(ValueError, match="rubro"):
        barrido.normalizar_rubros(["marcianos"])


# ----------------------------------------------------------------- quota


@pytest.mark.asyncio
@respx.mock
async def test_lo_que_queda_del_mes_limita_el_presupuesto(base):
    _usar_del_mes(897)
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder)

    assert barrido.presupuesto_efectivo(100)[0] == 3
    r = await barrido.barrer_ciudad("Pueblo", presupuesto=100)

    assert ruta.call_count == 3
    assert r.requests == 3
    assert _pueblo().en_curso == {"carniceria": 3}


@pytest.mark.asyncio
@respx.mock
async def test_con_el_mes_agotado_no_se_manda_nada(base):
    _usar_del_mes(900)
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder)

    r = await barrido.barrer_ciudad("Pueblo", presupuesto=100)

    assert ruta.call_count == 0
    assert r.requests == 0
    assert "mes" in r.mensaje.lower()


def test_el_uso_de_google_dice_usado_tope_y_restante(base):
    _usar_del_mes(120)

    uso = barrido.uso_de_google()

    assert uso["mes"] == {"usados": 120, "tope": 900, "quedan": 780}
    assert uso["hoy"] == {"usados": 120, "tope": 1000, "quedan": 880}


@pytest.mark.asyncio
@respx.mock
async def test_con_la_base_casi_llena_no_se_barre(base, monkeypatch):
    """The 500MB brake that used to stop the loop now guards the manual sweep."""
    monkeypatch.setattr(barrido, "base_llena", lambda: (True, 94.0))
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder)

    r = await barrido.barrer_ciudad("Pueblo", presupuesto=100)

    assert ruta.call_count == 0
    assert "94%" in r.mensaje


# ------------------------------------------------------------ re-sweeping


@pytest.mark.asyncio
@respx.mock
async def test_reiniciar_una_ciudad_permite_barrerla_de_nuevo(base):
    objetivos_mod.guardar(
        [Objetivo(ciudad="Pueblo", rubros_completos=["almacen", "carniceria"], leads_totales=7)]
    )
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder)

    objetivos_mod.reiniciar_progreso("Pueblo")
    await barrido.barrer_ciudad("Pueblo", presupuesto=3, rubros=["almacen"])

    assert ruta.call_count == 3
    pueblo = _pueblo()
    assert pueblo.en_curso == {"almacen": 3}
    assert pueblo.leads_totales == 10, "the historical lead count is kept"


@pytest.mark.asyncio
@respx.mock
async def test_una_ciudad_nueva_queda_registrada_al_barrerla(base):
    respx.post(ENDPOINT).mock(side_effect=_responder)

    await barrido.barrer_ciudad("Otro Pueblo", presupuesto=2)

    nuevo = next(o for o in objetivos_mod.cargar() if o.ciudad == "Otro Pueblo")
    assert nuevo.en_curso == {"carniceria": 2}
    assert nuevo.ultimos_rubros == []


# ------------------------------------------- existing behaviour still holds


def test_un_objetivos_json_viejo_se_sigue_cargando(base):
    """Old files carry fields that no longer exist (cooldown, forced turn, the
    single `avance` pair, the per-rubro objective). They must still load."""
    objetivos_mod.ARCHIVO.write_text(
        json.dumps(
            [
                {
                    "ciudad": "Vieja",
                    "ultima_corrida": "2026-01-01T00:00:00",
                    "prioritario": True,
                    "origen": "automatico",
                    "campo_raro": 1,
                },
                {"ciudad": "A medias", "avance": {"rubro": "almacen", "celda": 4}},
                {"ciudad": "Vieja", "rubro": "gimnasio", "leads_totales": 3},
            ]
        ),
        encoding="utf-8",
    )

    cargados = {o.ciudad: o for o in objetivos_mod.cargar()}

    assert set(cargados) == {"Vieja", "A medias"}
    assert cargados["Vieja"].leads_totales == 3
    # The old sweep walked the catalog in order: rubros before the saved one
    # were finished.
    assert cargados["A medias"].en_curso == {"almacen": 4}
    assert cargados["A medias"].rubros_completos == ["carniceria"]


@pytest.mark.asyncio
@respx.mock
async def test_prospectar_un_rubro_suelto_sigue_andando(base):
    """`leadhunter prospectar RUBRO CIUDAD` walks every cell for that rubro."""
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder)

    r = await motor.prospectar("almacen", "Pueblo", proveedor=motor.crear_proveedor())

    assert set(_consultas(ruta)) == {CONSULTA["almacen"]}
    assert ruta.call_count == len(CELDAS)
    assert r.nuevos == len(CELDAS)


@pytest.mark.asyncio
async def test_el_barrido_de_overture_por_barrer_zona_sigue_terminando(base):
    """Providers that cannot resume ignore selection and progress, and finish."""
    from leadhunter.prospeccion.base import NegocioCrudo, Proveedor

    class _Overture(Proveedor):
        nombre = "overture"

        async def buscar(self, rubro, zona):
            return [
                NegocioCrudo(
                    place_id="o1", nombre="Uno", telefono="+5492211234567", categoria="butcher_shop"
                )
            ]

    r = await motor.barrer_zona(
        "Pueblo",
        proveedor=_Overture(),
        rubros=["almacen"],
        progreso={"completos": [], "en_curso": {}},
    )

    assert r.nuevos == 1
    assert r.avance is None and r.rubros_terminados == [] and r.requests == 0
