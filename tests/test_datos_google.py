"""Everything Google returns about a business is requested and kept (S2-S4).

- S2: each Text Search is restricted to the cell's rectangle, so a sweep of one
  city does not pay for businesses of the next one.
- S3: the field mask asks for the Pro, Enterprise and Atmosphere fields, and a
  sweep stores them: one column per value, reviews in their own table, the raw
  answer as a backup. A re-sweep refreshes them; the 30-day purge clears them.
- S4: optional search parameters chosen in the panel travel into every request
  of the sweep, and only when chosen.

Everything runs against in-memory SQLite and respx: no network, no Supabase.
"""

import json
from datetime import date, timedelta

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter import objetivos as objetivos_mod
from leadhunter.config import get_config
from leadhunter.cuota import ControlDeCuota
from leadhunter.models import COLUMNAS_FICHA_GOOGLE, Base, Fuente, Lead, Resena, ahora
from leadhunter.objetivos import Objetivo
from leadhunter.prospeccion import barrido, motor, rubros
from leadhunter.prospeccion.base import ParametrosBusqueda, Zona
from leadhunter.prospeccion.google_places import (
    CAMPOS,
    ENDPOINT,
    FICHA,
    ProveedorGooglePlaces,
)
from leadhunter.retencion import purgar_datos_vencidos
from leadhunter.web import barrido as barrido_web
from leadhunter.web import crear_app

ZONA = Zona("Pueblo", -35.0, -58.0, -34.99, -57.99)

# A place as Google answers it with the full field mask (trimmed to what the
# parser reads, plus a couple of fields that only live in the raw backup).
PLACE = {
    "id": "p1",
    "displayName": {"text": "Peluquería Rosa", "languageCode": "es"},
    "formattedAddress": "Calle 7 1234, B2942 Baradero, Provincia de Buenos Aires, Argentina",
    "shortFormattedAddress": "Calle 7 1234, Baradero",
    "adrFormatAddress": "<span>Calle 7 1234</span>",
    "postalAddress": {
        "postalCode": "B2942",
        "locality": "Baradero",
        "administrativeArea": "Provincia de Buenos Aires",
    },
    "plusCode": {"globalCode": "48Q3XXXX+XX"},
    "location": {"latitude": -33.81, "longitude": -59.5},
    "viewport": {"low": {"latitude": -33.82}, "high": {"latitude": -33.80}},
    "businessStatus": "OPERATIONAL",
    "primaryType": "hair_salon",
    "primaryTypeDisplayName": {"text": "Peluquería", "languageCode": "es"},
    "types": ["hair_salon", "beauty_salon", "point_of_interest"],
    "pureServiceAreaBusiness": False,
    "openingDate": {"year": 2015, "month": 3, "day": 2},
    "timeZone": {"id": "America/Argentina/Buenos_Aires"},
    "utcOffsetMinutes": -180,
    "googleMapsUri": "https://maps.google.com/?cid=123",
    "photos": [{"name": "places/p1/photos/a"}, {"name": "places/p1/photos/b"}],
    "accessibilityOptions": {"wheelchairAccessibleEntrance": True},
    "internationalPhoneNumber": "+54 3329 15-412345",
    "nationalPhoneNumber": "03329 15-412345",
    "websiteUri": "https://instagram.com/peluqueriarosa",
    "rating": 4.6,
    "userRatingCount": 87,
    "priceLevel": "PRICE_LEVEL_MODERATE",
    "priceRange": {
        "startPrice": {"currencyCode": "ARS", "units": "10000"},
        "endPrice": {"currencyCode": "ARS", "units": "20000", "nanos": 500000000},
    },
    "regularOpeningHours": {"weekdayDescriptions": ["lunes: 9:00–18:00"]},
    "currentOpeningHours": {"openNow": True},
    "editorialSummary": {"text": "Peluquería de barrio."},
    "generativeSummary": {"overview": {"text": "Cortes y color."}},
    "reviewSummary": {"text": {"text": "La gente destaca la atención."}},
    "reservable": True,
    "delivery": False,
    "takeout": None,
    "allowsDogs": True,
    "paymentOptions": {"acceptsCreditCards": True, "acceptsCashOnly": False},
    "parkingOptions": {"freeStreetParking": True},
    "reviews": [
        {
            "rating": 5,
            "text": {"text": "Excelente", "languageCode": "es"},
            "originalText": {"text": "Excelente", "languageCode": "es"},
            "authorAttribution": {"displayName": "Ana"},
            "publishTime": "2026-10-01T12:00:00Z",
            "relativePublishTimeDescription": "hace un mes",
        },
        {
            "rating": 3,
            "text": {"text": "Bien", "languageCode": "es"},
            "originalText": {"text": "Good", "languageCode": "en"},
            "authorAttribution": {"displayName": "Bob"},
            "publishTime": "2026-09-01T12:00:00.123456Z",
            "relativePublishTimeDescription": "hace 2 meses",
        },
    ],
}


@pytest.fixture
def base(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))

    async def sin_geocoding(ciudad, pais="AR"):
        return Zona(ciudad, ZONA.lat_min, ZONA.lon_min, ZONA.lat_max, ZONA.lon_max)

    monkeypatch.setattr(motor, "geocodificar", sin_geocoding)
    monkeypatch.setattr(rubros, "RUBROS", {"carniceria": rubros.RUBROS["carniceria"]})
    return engine


def _proveedor(parametros: ParametrosBusqueda | None = None) -> ProveedorGooglePlaces:
    p = ProveedorGooglePlaces(api_key="clave-de-prueba", lado_celda_m=50_000)
    p._cuota = ControlDeCuota("google", cuota_diaria=1000, cuota_mensual=1000)
    p.parametros = parametros
    return p


def _responder_con(*places):
    def responder(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"places": list(places)})

    return responder


def _cuerpos(ruta) -> list[dict]:
    return [json.loads(c.request.content) for c in ruta.calls]


# ------------------------------------------------------------------ S2


@respx.mock
async def test_la_busqueda_se_restringe_al_rectangulo_de_la_celda(base):
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder_con())

    await motor.barrer_zona("Pueblo", proveedor=_proveedor())

    (cuerpo,) = _cuerpos(ruta)
    assert "locationBias" not in cuerpo
    assert cuerpo["locationRestriction"] == {
        "rectangle": {
            "low": {"latitude": ZONA.lat_min, "longitude": ZONA.lon_min},
            "high": {"latitude": ZONA.lat_max, "longitude": ZONA.lon_max},
        }
    }


# ------------------------------------------------------------------ S3


def test_el_field_mask_pide_los_campos_pro_enterprise_y_atmosphere():
    pedidos = set(CAMPOS.split(","))
    for campo in (
        "places.rating",
        "places.userRatingCount",
        "places.regularOpeningHours",
        "places.currentOpeningHours",
        "places.priceLevel",
        "places.priceRange",
        "places.pureServiceAreaBusiness",
        "places.primaryType",
        "places.types",
        "places.reviews",
        "places.reviewSummary",
        "places.editorialSummary",
        "places.generativeSummary",
        "places.paymentOptions",
        "places.parkingOptions",
        "places.accessibilityOptions",
        "places.reservable",
        "places.servesCocktails",
        "places.goodForWatchingSports",
        "places.nationalPhoneNumber",
        "places.websiteUri",
        "places.internationalPhoneNumber",
        "nextPageToken",
    ):
        assert campo in pedidos, campo
    # Irrelevant to a prospect database: never asked for.
    for campo in ("places.iconMaskBaseUri", "places.evChargeOptions", "places.fuelOptions"):
        assert campo not in pedidos


def test_cada_columna_de_la_ficha_tiene_quien_la_llene():
    assert set(FICHA) == set(COLUMNAS_FICHA_GOOGLE)


@respx.mock
async def test_un_barrido_guarda_la_ficha_las_resenas_y_la_respuesta_cruda(base):
    respx.post(ENDPOINT).mock(side_effect=_responder_con(PLACE))

    r = await motor.barrer_zona("Pueblo", proveedor=_proveedor())

    assert r.nuevos == 1
    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.calificacion == 4.6
        assert lead.cantidad_resenas == 87
        assert lead.sin_local is False
        assert lead.tipo_principal == "hair_salon"
        assert lead.tipo_principal_nombre == "Peluquería"
        assert lead.tipos == ["hair_salon", "beauty_salon", "point_of_interest"]
        assert lead.nivel_precio == "PRICE_LEVEL_MODERATE"
        assert (lead.precio_desde, lead.precio_hasta, lead.precio_moneda) == (
            10000.0,
            20000.5,
            "ARS",
        )
        assert lead.fecha_apertura == date(2015, 3, 2)
        assert lead.telefono_nacional == "03329 15-412345"
        assert lead.codigo_postal == "B2942"
        assert lead.localidad == "Baradero"
        assert lead.provincia == "Provincia de Buenos Aires"
        assert lead.direccion_corta == "Calle 7 1234, Baradero"
        assert lead.plus_code == "48Q3XXXX+XX"
        assert lead.zona_horaria == "America/Argentina/Buenos_Aires"
        assert lead.google_maps_uri == "https://maps.google.com/?cid=123"
        assert lead.cantidad_fotos == 2
        assert lead.estado_negocio == "OPERATIONAL"
        assert lead.resumen_editorial == "Peluquería de barrio."
        assert lead.resumen_generativo == "Cortes y color."
        assert lead.resumen_resenas == "La gente destaca la atención."
        assert lead.horarios == {
            "regulares": {"weekdayDescriptions": ["lunes: 9:00–18:00"]},
            "actuales": {"openNow": True},
        }
        assert lead.acepta_reservas is True
        assert lead.delivery is False
        # Google omitted it or said null: unknown, not "no".
        assert lead.para_llevar is None
        assert lead.sirve_cerveza is None
        assert lead.admite_perros is True
        assert lead.acepta_tarjeta_credito is True
        assert lead.solo_efectivo is False
        assert lead.acepta_tarjeta_debito is None
        assert lead.estacionamiento_calle_gratis is True
        assert lead.acceso_silla_entrada is True
        assert lead.datos_google == PLACE
        # The existing fields are filled as before.
        assert lead.telefono_original == "+54 3329 15-412345"
        assert lead.detalle_diagnostico == {
            "redes": {"instagram": "https://instagram.com/peluqueriarosa"}
        }

        resenas = sorted(s.scalars(select(Resena)), key=lambda x: x.autor)
        assert [(x.lead_id, x.autor, x.calificacion, x.texto) for x in resenas] == [
            (lead.id, "Ana", 5, "Excelente"),
            (lead.id, "Bob", 3, "Bien"),
        ]
        bob = resenas[1]
        assert (bob.texto_original, bob.idioma_original) == ("Good", "en")
        assert bob.hace_cuanto == "hace 2 meses"
        assert bob.publicada_en.date() == date(2026, 9, 1)


@respx.mock
async def test_volver_a_barrir_refresca_la_ficha_y_reemplaza_las_resenas(base):
    respx.post(ENDPOINT).mock(side_effect=_responder_con(PLACE))
    await motor.barrer_zona("Pueblo", proveedor=_proveedor())
    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        lead.datos_refrescados_en = ahora() - timedelta(days=20)
        id_original = lead.id

    cambiado = {
        **PLACE,
        "rating": 4.1,
        "userRatingCount": 90,
        "reservable": False,
        "reviews": [
            {
                "rating": 1,
                "text": {"text": "Cerrado", "languageCode": "es"},
                "authorAttribution": {"displayName": "Carla"},
            }
        ],
    }
    respx.post(ENDPOINT).mock(side_effect=_responder_con(cambiado))
    r = await motor.barrer_zona("Pueblo", proveedor=_proveedor())

    assert (r.nuevos, r.ya_estaban) == (0, 1)
    with db.sesion() as s:
        (lead,) = s.scalars(select(Lead)).all()
        assert lead.id == id_original
        assert (lead.calificacion, lead.cantidad_resenas, lead.acepta_reservas) == (
            4.1,
            90,
            False,
        )
        assert lead.datos_google["rating"] == 4.1
        assert (ahora() - lead.datos_refrescados_en.replace(tzinfo=ahora().tzinfo)).days == 0
        assert [x.autor for x in s.scalars(select(Resena))] == ["Carla"]


@respx.mock
async def test_la_purga_vacia_la_ficha_la_respuesta_cruda_y_las_resenas(base):
    respx.post(ENDPOINT).mock(side_effect=_responder_con(PLACE))
    await motor.barrer_zona("Pueblo", proveedor=_proveedor())
    with db.sesion() as s:
        s.scalar(select(Lead)).datos_refrescados_en = ahora() - timedelta(days=45)

    assert purgar_datos_vencidos() == 1

    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.place_id == "p1"
        for columna in COLUMNAS_FICHA_GOOGLE:
            assert getattr(lead, columna) is None, columna
        assert s.scalar(select(func.count()).select_from(Resena)) == 0
        # SQL NULL, not a JSON 'null': the backup is really gone.
        assert s.scalar(select(func.count()).where(Lead.datos_google.is_(None))) == 1


@respx.mock
async def test_compactar_un_descartado_vacia_la_ficha_y_las_resenas(base):
    from leadhunter.models import EstadoLead
    from leadhunter.retencion import compactar_descartados

    respx.post(ENDPOINT).mock(side_effect=_responder_con(PLACE))
    await motor.barrer_zona("Pueblo", proveedor=_proveedor())
    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        lead.estado = EstadoLead.SIN_CONTACTO
        lead.actualizado_en = ahora() - timedelta(days=60)

    assert compactar_descartados() == 1

    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.place_id == "p1"
        for columna in COLUMNAS_FICHA_GOOGLE:
            assert getattr(lead, columna) is None, columna
        assert s.scalar(select(func.count()).select_from(Resena)) == 0


async def test_archivar_un_lead_se_lleva_sus_resenas(base):
    from leadhunter.models import MotivoDescarte

    with db.sesion() as s:
        lead = Lead(
            fuente=Fuente.GOOGLE,
            place_id="p9",
            nombre="X",
            rubro="carniceria",
            ciudad="Pueblo",
            resenas=[Resena(autor="Ana", calificacion=5)],
        )
        s.add(lead)
    with db.sesion() as s:
        db.archivar_lead(s, s.scalar(select(Lead)), MotivoDescarte.WEB_OK)
    with db.sesion() as s:
        assert s.scalar(select(func.count()).select_from(Resena)) == 0


# ------------------------------------------------------------------ S4


@respx.mock
async def test_sin_parametros_no_se_manda_ningun_filtro(base):
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder_con())

    await motor.barrer_zona("Pueblo", proveedor=_proveedor())

    (cuerpo,) = _cuerpos(ruta)
    assert set(cuerpo) == {
        "textQuery",
        "includedType",
        "languageCode",
        "regionCode",
        "pageSize",
        "locationRestriction",
    }


@pytest.mark.parametrize(
    ("parametros", "esperado"),
    [
        (ParametrosBusqueda(incluir_sin_local=True), {"includePureServiceAreaBusinesses": True}),
        (ParametrosBusqueda(calificacion_minima=3.5), {"minRating": 3.5}),
        (
            ParametrosBusqueda(niveles_precio=("PRICE_LEVEL_INEXPENSIVE",)),
            {"priceLevels": ["PRICE_LEVEL_INEXPENSIVE"]},
        ),
        (ParametrosBusqueda(abierto_ahora=True), {"openNow": True}),
        (ParametrosBusqueda(tipo_estricto=True), {"strictTypeFiltering": True}),
    ],
)
@respx.mock
async def test_cada_parametro_viaja_solo_si_se_eligio(base, parametros, esperado):
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder_con())

    await motor.barrer_zona("Pueblo", proveedor=_proveedor(parametros))

    (cuerpo,) = _cuerpos(ruta)
    extra = {
        k: v
        for k, v in cuerpo.items()
        if k
        in {
            "includePureServiceAreaBusinesses",
            "minRating",
            "priceLevels",
            "openNow",
            "strictTypeFiltering",
        }
    }
    assert extra == esperado


@respx.mock
async def test_los_parametros_viajan_en_cada_pagina(base):
    pagina = {"places": [], "nextPageToken": "t"}
    ruta = respx.post(ENDPOINT).mock(
        side_effect=[httpx.Response(200, json=pagina), httpx.Response(200, json={"places": []})]
    )

    await motor.barrer_zona("Pueblo", proveedor=_proveedor(ParametrosBusqueda(abierto_ahora=True)))

    assert [c.get("openNow") for c in _cuerpos(ruta)] == [True, True]


# ------------------------------------------------------- S4 through the panel


@pytest.fixture
def panel(tmp_path, monkeypatch, base):
    monkeypatch.setattr(objetivos_mod, "ARCHIVO", tmp_path / "objetivos.json")
    objetivos_mod.guardar([Objetivo(ciudad="Pueblo")])
    monkeypatch.setattr(barrido_web, "BARRIDO", barrido_web.nuevo_registro())
    c = get_config()
    monkeypatch.setattr(c, "google_maps_api_key", "clave-de-prueba")
    monkeypatch.setattr(c, "google_cuota_mensual", 900)
    monkeypatch.setattr(c, "google_cuota_diaria", 200)

    def crear(cual=None, limite_requests=None):
        p = ProveedorGooglePlaces(
            api_key="clave-de-prueba", lado_celda_m=50_000, limite_requests=limite_requests
        )
        p._cuota = ControlDeCuota("google", 1000, limite_corrida=limite_requests, cuota_mensual=900)
        return p

    monkeypatch.setattr(motor, "crear_proveedor", crear)
    with TestClient(crear_app()) as cliente:
        yield cliente


def _esperar_fin(cliente):
    import time

    for _ in range(500):
        if not cliente.get("/api/barrido/estado").json()["corriendo"]:
            return
        time.sleep(0.01)
    raise AssertionError("the sweep never finished")


def test_el_formulario_recibe_los_niveles_de_precio(panel):
    d = panel.get("/api/barrido").json()
    assert [n["clave"] for n in d["niveles_precio"]] == [
        "PRICE_LEVEL_INEXPENSIVE",
        "PRICE_LEVEL_MODERATE",
        "PRICE_LEVEL_EXPENSIVE",
        "PRICE_LEVEL_VERY_EXPENSIVE",
    ]
    assert all(n["etiqueta"] for n in d["niveles_precio"])


@respx.mock
def test_los_parametros_del_panel_llegan_a_google(panel):
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder_con())

    r = panel.post(
        "/api/barrido",
        json={
            "ciudad": "Pueblo",
            "presupuesto": 5,
            "incluir_sin_local": True,
            "calificacion_minima": 4.5,
            "niveles_precio": ["PRICE_LEVEL_MODERATE"],
            "abierto_ahora": True,
            "tipo_estricto": True,
        },
    )
    assert r.status_code == 202, r.text
    _esperar_fin(panel)

    (cuerpo,) = _cuerpos(ruta)
    assert cuerpo["includePureServiceAreaBusinesses"] is True
    assert cuerpo["minRating"] == 4.5
    assert cuerpo["priceLevels"] == ["PRICE_LEVEL_MODERATE"]
    assert cuerpo["openNow"] is True
    assert cuerpo["strictTypeFiltering"] is True


@pytest.mark.parametrize(
    ("extra", "pista"),
    [
        ({"calificacion_minima": 5.5}, "calificación"),
        ({"calificacion_minima": -1}, "calificación"),
        ({"calificacion_minima": 3.3}, "calificación"),
        ({"niveles_precio": ["CARISIMO"]}, "precio"),
        ({"niveles_precio": ["PRICE_LEVEL_FREE"]}, "precio"),
    ],
)
@respx.mock
def test_un_parametro_invalido_se_rechaza_sin_mandar_nada(panel, extra, pista):
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder_con())

    r = panel.post("/api/barrido", json={"ciudad": "Pueblo", "presupuesto": 5, **extra})

    assert r.status_code == 400
    assert pista in r.json()["detail"].lower()
    assert not ruta.called
    assert not barrido_web.BARRIDO.ocupado


async def test_barrer_ciudad_sin_parametros_deja_el_proveedor_como_antes(
    base, monkeypatch, tmp_path
):
    monkeypatch.setattr(objetivos_mod, "ARCHIVO", tmp_path / "objetivos.json")
    objetivos_mod.guardar([Objetivo(ciudad="Pueblo")])
    c = get_config()
    monkeypatch.setattr(c, "google_cuota_mensual", 900)
    monkeypatch.setattr(c, "google_cuota_diaria", 200)
    vistos = []

    class Falso:
        nombre = "google"
        parametros = "sin tocar"

        async def cerrar(self):
            pass

    async def barrer_zona(ciudad, proveedor, **kw):
        vistos.append(proveedor.parametros)
        return motor.ResultadoProspeccion(rubro="(barrido)", ciudad=ciudad, proveedor="google")

    monkeypatch.setattr(motor, "crear_proveedor", lambda *a, **kw: Falso())
    monkeypatch.setattr(motor, "barrer_zona", barrer_zona)

    await barrido.barrer_ciudad("Pueblo", presupuesto=3)
    await barrido.barrer_ciudad(
        "Pueblo", presupuesto=3, parametros=ParametrosBusqueda(abierto_ahora=True)
    )

    assert vistos == [None, ParametrosBusqueda(abierto_ahora=True)]


def test_un_barrido_del_panel_sin_parametros_no_manda_filtros(panel, monkeypatch):
    llegaron = []

    async def falso(
        ciudad, presupuesto, rubros=None, informar=None, parametros=None, modo="rubros"
    ):
        llegaron.append(parametros)
        return barrido.ResultadoBarrido(ciudad=ciudad, mensaje="Listo")

    monkeypatch.setattr(barrido, "barrer_ciudad", falso)

    r = panel.post("/api/barrido", json={"ciudad": "Pueblo", "presupuesto": 5})
    assert r.status_code == 202, r.text
    _esperar_fin(panel)

    assert llegaron == [None]


@respx.mock
async def test_un_lead_purgado_que_vuelve_a_aparecer_se_vuelve_a_purgar(base):
    respx.post(ENDPOINT).mock(side_effect=_responder_con(PLACE))
    await motor.barrer_zona("Pueblo", proveedor=_proveedor())
    with db.sesion() as s:
        s.scalar(select(Lead)).datos_refrescados_en = ahora() - timedelta(days=45)
    assert purgar_datos_vencidos() == 1

    # The re-sweep brings the card back and restores what the purge emptied...
    await motor.barrer_zona("Pueblo", proveedor=_proveedor())
    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.nombre == "Peluquería Rosa"
        assert lead.telefono_original == "+54 3329 15-412345"
        assert lead.calificacion == 4.6
        # ...so the 30-day clock restarts and the next purge sees it again.
        lead.datos_refrescados_en = ahora() - timedelta(days=45)
    assert purgar_datos_vencidos() == 1
    with db.sesion() as s:
        assert s.scalar(select(Lead)).calificacion is None


# ------------------------------------------- rubro types Google accepts

# The `base` fixture narrows the catalog to one rubro; keep the real one here.
CATALOGO_COMPLETO = dict(rubros.RUBROS)


def test_cada_tipo_de_rubro_es_uno_que_google_acepta():
    """A type outside Table A gets HTTP 400 "Invalid included_type": the rubro never sweeps."""
    from leadhunter.prospeccion.tipos_google import TABLA_A

    invalidos = {
        r.clave: r.tipo_google
        for r in CATALOGO_COMPLETO.values()
        if r.tipo_google is not None and r.tipo_google not in TABLA_A
    }
    assert invalidos == {}


@respx.mock
@pytest.mark.parametrize("clave", ["optica", "imprenta"])
async def test_un_rubro_sin_tipo_de_google_se_busca_solo_por_texto(base, monkeypatch, clave):
    rubro = CATALOGO_COMPLETO[clave]
    monkeypatch.setattr(rubros, "RUBROS", {clave: rubro})
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder_con())

    await motor.barrer_zona("Pueblo", proveedor=_proveedor())

    (cuerpo,) = _cuerpos(ruta)
    assert "includedType" not in cuerpo
    assert cuerpo["textQuery"] == rubro.consulta_google


@respx.mock
async def test_un_rubro_con_tipo_de_google_lo_sigue_mandando(base):
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder_con())

    await motor.barrer_zona("Pueblo", proveedor=_proveedor())

    (cuerpo,) = _cuerpos(ruta)
    assert cuerpo["includedType"] == "butcher_shop"


@respx.mock
async def test_el_filtro_estricto_no_viaja_en_un_rubro_sin_tipo(base, monkeypatch):
    """strictTypeFiltering only means something next to includedType."""
    monkeypatch.setattr(rubros, "RUBROS", {"optica": CATALOGO_COMPLETO["optica"]})
    ruta = respx.post(ENDPOINT).mock(side_effect=_responder_con())

    await motor.barrer_zona("Pueblo", proveedor=_proveedor(ParametrosBusqueda(tipo_estricto=True)))

    (cuerpo,) = _cuerpos(ruta)
    assert "strictTypeFiltering" not in cuerpo
    assert "includedType" not in cuerpo
