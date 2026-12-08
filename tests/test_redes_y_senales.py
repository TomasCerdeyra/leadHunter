"""T2 of datos-google: social columns in the leads grid (S1), the sweep filters
in the panel form (S4) and the owner signals per rubro in Rendimiento (S5).
"""

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter import objetivos as objetivos_mod
from leadhunter.models import Base, Contacto, Diagnostico, EstadoLead, Fuente, Lead
from leadhunter.objetivos import Objetivo
from leadhunter.rendimiento import parece_nombre_de_persona
from leadhunter.web import crear_app


@pytest.fixture
def cliente(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(objetivos_mod, "ARCHIVO", tmp_path / "objetivos.json")
    objetivos_mod.guardar([Objetivo(ciudad="La Plata")])
    with TestClient(crear_app()) as c:
        yield c


_n = 0


def _lead(s, **kw) -> Lead:
    global _n
    _n += 1
    base = dict(
        fuente=Fuente.GOOGLE,
        place_id=f"pid-{_n}",
        nombre="Full Gym",
        rubro="gimnasio",
        ciudad="La Plata",
        estado=EstadoLead.AUDITADO,
        diagnostico=Diagnostico.SOLO_REDES,
    )
    lead = Lead(**{**base, **kw})
    s.add(lead)
    return lead


def _por_nombre(cliente) -> dict:
    return {l["nombre"]: l for l in cliente.get("/api/leads").json()["items"]}


# --- S1: Instagram and Facebook in the leads grid ---------------------------


def test_los_leads_traen_el_instagram_y_el_facebook_con_su_usuario(cliente):
    with db.sesion() as s:
        _lead(
            s,
            nombre="Club Gym",
            detalle_diagnostico={
                "redes": {
                    "instagram": "https://www.instagram.com/clubgymbaradero?igsh=abc123",
                    "facebook": "https://www.facebook.com/clubgym.baradero/",
                }
            },
        )

    l = _por_nombre(cliente)["Club Gym"]
    assert l["red_instagram"] == {
        "url": "https://www.instagram.com/clubgymbaradero?igsh=abc123",
        "usuario": "clubgymbaradero",
        "verificada": False,
    }
    assert l["red_facebook"]["usuario"] == "clubgym.baradero"


def test_sin_redes_las_dos_columnas_vienen_vacias(cliente):
    with db.sesion() as s:
        _lead(s, nombre="Sin nada", detalle_diagnostico=None)
        _lead(s, nombre="Solo web", detalle_diagnostico={"redes": {"web": "https://x.com.ar"}})

    leads = _por_nombre(cliente)
    for nombre in ("Sin nada", "Solo web"):
        assert leads[nombre]["red_instagram"] is None
        assert leads[nombre]["red_facebook"] is None


def test_la_red_verificada_gana_sobre_la_que_no(cliente):
    with db.sesion() as s:
        _lead(
            s,
            nombre="Dos",
            detalle_diagnostico={
                "redes": {"instagram": "https://instagram.com/viejo"},
                "redes_verificadas": {"instagram": "https://instagram.com/nuevo/"},
            },
        )

    ig = _por_nombre(cliente)["Dos"]["red_instagram"]
    assert ig["usuario"] == "nuevo"
    assert ig["verificada"] is True


def test_un_facebook_numerico_muestra_el_id(cliente):
    with db.sesion() as s:
        _lead(
            s,
            nombre="Num",
            detalle_diagnostico={
                "redes": {
                    "facebook": "https://www.facebook.com/profile.php?id=100063",
                }
            },
        )

    assert _por_nombre(cliente)["Num"]["red_facebook"]["usuario"] == "100063"


def test_los_campos_que_ya_traian_los_leads_siguen_iguales(cliente):
    with db.sesion() as s:
        lead = _lead(s, nombre="Viejo", sitio_web="https://viejo.com", tiene_instagram=True)
        lead.contacto = Contacto(telefono_e164="+5492214774870", es_movil=True)

    l = _por_nombre(cliente)["Viejo"]
    previos = {
        "id",
        "nombre",
        "direccion",
        "rubro",
        "ciudad",
        "estado",
        "diagnostico",
        "prioridad",
        "puntaje",
        "vitalidad",
        "instagram",
        "cadena",
        "sitio_web",
        "telefono",
        "ambiguo",
        "whatsapp",
        "email",
        "advertencia",
    }
    assert previos <= set(l)
    assert l["instagram"] is True, "the old boolean keeps its meaning"
    assert l["telefono"] == "+5492214774870"
    assert l["sitio_web"] == "https://viejo.com"
    assert l["diagnostico"] == "SOLO_REDES"


def test_la_grilla_tiene_las_columnas_instagram_y_facebook(cliente):
    html = cliente.get("/").text
    cabecera = re.search(r'<table id="tablaLeads">.*?</thead>', html, re.S).group(0)
    assert "<th>Instagram</th>" in cabecera
    assert "<th>Facebook</th>" in cabecera
    assert "red_instagram" in html and "red_facebook" in html


# --- S4: the sweep filters in the form ---------------------------------------


def test_el_formulario_de_barrido_ofrece_los_filtros(cliente):
    html = cliente.get("/").text
    assert "Incluir negocios sin local (a domicilio)" in html
    assert "Calificación mínima" in html
    assert "Solo abiertos ahora" in html
    assert "Solo negocios del tipo exacto del rubro" in html
    for id_ in ("bSinLocal", "bCalificacion", "bPrecios", "bAbierto", "bEstricto"):
        assert f'id="{id_}"' in html
    # The JS sends them in the POST body.
    for campo in (
        "incluir_sin_local",
        "calificacion_minima",
        "niveles_precio",
        "abierto_ahora",
        "tipo_estricto",
    ):
        assert campo in html
    # 0.5 .. 5 in half steps.
    assert 'value="0.5"' in html and 'value="5"' in html


# --- S5: owner signals per rubro ---------------------------------------------


@pytest.mark.parametrize(
    "nombre",
    [
        "Dr. Juan Pérez",
        "Dra. Ana Gómez",
        "Lic. Martínez",
        "Arq. Sosa",
        "Ing. Rodríguez",
        "Cdor. Fernández",
        "Prof. Ruiz",
        "María Gómez",
        "Peluquería María López",
        "Juan Pérez Electricista",
    ],
)
def test_reconoce_nombres_de_persona(nombre):
    assert parece_nombre_de_persona(nombre) is True


@pytest.mark.parametrize(
    "nombre",
    [
        "Full Gym",
        "Club Gym Baradero",
        "Farmacia Central",
        "FERRETERIA EL TORNILLO",
        "Panadería La Espiga",
        "Gimnasio",
        "",
        None,
        "Ingeniería Total",
        "Pizzería Don Juan",
        "Estudio Jurídico",
    ],
)
def test_no_confunde_negocios_con_personas(nombre):
    assert parece_nombre_de_persona(nombre) is False


def _sembrar_senales(s):
    # gimnasio: 4 leads.
    a = _lead(
        s, rubro="gimnasio", nombre="Juan Pérez", sin_local=True, cantidad_resenas=5, sitio_web=None
    )
    a.contacto = Contacto(telefono_e164="+5492215550001", es_movil=True)
    b = _lead(
        s,
        rubro="gimnasio",
        nombre="Full Gym",
        sin_local=False,
        cantidad_resenas=50,
        sitio_web="https://fullgym.com",
    )
    # A landline never counts as an owner signal.
    b.contacto = Contacto(telefono_e164="+542214774870", es_movil=False)
    _lead(
        s,
        rubro="gimnasio",
        nombre="Club Gym",
        sin_local=None,
        cantidad_resenas=None,
        sitio_web="https://club.com",
    )
    _lead(s, rubro="gimnasio", nombre="Gym Box", cantidad_resenas=19, sitio_web="")
    # plomero: 2 leads, both full of signals.
    for i, nombre in enumerate(("Carlos Díaz", "Dr. Plomo")):
        p = _lead(
            s, rubro="plomero", nombre=nombre, sin_local=True, cantidad_resenas=2, sitio_web=None
        )
        p.contacto = Contacto(telefono_e164=f"+54922155500{10 + i}", es_movil=True)
    # rubro too small for the threshold.
    _lead(s, rubro="cerrajero", nombre="Uno Solo")


def test_las_senales_de_duenio_por_rubro(cliente):
    with db.sesion() as s:
        _sembrar_senales(s)

    d = cliente.get("/api/rendimiento", params={"minimo": 2}).json()
    filas = {f["rubro"]: f for f in d["senales_por_rubro"]}
    assert set(filas) == {"gimnasio", "plomero"}, "cerrajero has 1 lead < minimo"

    g = filas["gimnasio"]
    assert g["leads"] == 4
    assert g["sin_local"] == 25.0
    assert g["celular"] == 25.0, "the landline of Full Gym does not count"
    assert g["pocas_resenas"] == 50.0  # 5 and 19; 50 no, NULL no
    assert g["resenas_sin_dato"] == 1
    assert g["sin_web"] == 50.0  # None and ""
    assert g["nombre_persona"] == 25.0
    # 1+1+1+1+1 (Juan Pérez) + 0 + 0 + 2 (Gym Box: few reviews, no web) = 7 / 4
    assert g["senales_promedio"] == 1.75

    p = filas["plomero"]
    assert p["leads"] == 2
    for clave in ("sin_local", "celular", "pocas_resenas", "sin_web", "nombre_persona"):
        assert p[clave] == 100.0
    assert p["senales_promedio"] == 5.0

    assert [f["rubro"] for f in d["senales_por_rubro"]] == ["plomero", "gimnasio"]


def test_un_fijo_nunca_cuenta_como_senial(cliente):
    with db.sesion() as s:
        for i in range(3):
            l = _lead(
                s, rubro="kiosco", nombre="Kiosco", sitio_web="https://k.com", cantidad_resenas=100
            )
            l.contacto = Contacto(telefono_e164=f"+54221477480{i}", es_movil=False)

    (fila,) = cliente.get("/api/rendimiento", params={"minimo": 1}).json()["senales_por_rubro"]
    assert fila["celular"] == 0.0
    assert fila["senales_promedio"] == 0.0


def test_el_tablero_de_rendimiento_sigue_igual(cliente):
    with db.sesion() as s:
        for _ in range(3):
            _lead(s, rubro="gimnasio", ciudad="La Plata")

    d = cliente.get("/api/rendimiento", params={"minimo": 1}).json()
    assert d["tablero"] == [
        {
            "rubro": "gimnasio",
            "ciudad": "La Plata",
            "encontrados": 3,
            "vendibles": 3,
            "tasa": 100.0,
            "calidad": 100.0,
        }
    ]


def test_la_pagina_de_rendimiento_tiene_la_tabla_de_senales(cliente):
    html = cliente.get("/").text
    assert "Señales de dueño por rubro" in html
    assert 'id="tablaSenales"' in html
    assert "senales_por_rubro" in html


# --- The grid shows the phone whatever the audit decided ---------------------


def test_sin_contacto_asignado_la_grilla_muestra_el_telefono_de_google(cliente):
    """A lead the audit kept as not sellable (web OK) still shows Google's number."""
    with db.sesion() as s:
        _lead(
            s,
            nombre="Momo",
            estado=EstadoLead.NO_VENDIBLE,
            diagnostico=Diagnostico.WEB_OK,
            telefono_original="+54 9 3329 59-8081",
        )
        _lead(s, nombre="Sin numero", telefono_original=None)

    leads = _por_nombre(cliente)
    assert leads["Momo"]["telefono"] == "+54 9 3329 59-8081"
    assert leads["Sin numero"]["telefono"] is None


def test_con_contacto_asignado_la_grilla_sigue_mostrando_el_del_contacto(cliente):
    with db.sesion() as s:
        contacto = Contacto(telefono_e164="+5493329630924", es_movil=True, origen="html_web")
        s.add(contacto)
        _lead(s, nombre="Penino", telefono_original="+54 3329 42-6233", contacto=contacto)

    assert _por_nombre(cliente)["Penino"]["telefono"] == "+5493329630924"


def test_la_grilla_muestra_el_mail_de_la_web_aunque_no_sea_para_contactar(cliente):
    with db.sesion() as s:
        _lead(
            s,
            nombre="Fauro",
            estado=EstadoLead.NO_VENDIBLE,
            diagnostico=Diagnostico.WEB_OK,
            detalle_diagnostico={"email_web": "info@fauro.com.ar"},
        )
        _lead(s, nombre="Sin mail")

    leads = _por_nombre(cliente)
    assert leads["Fauro"]["email"] == "info@fauro.com.ar"
    assert leads["Sin mail"]["email"] is None
