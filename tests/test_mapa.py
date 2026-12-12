"""Tests of the panel's map: the leads with coordinates and the swept zone.

Same setup as test_panel.py: in-memory SQLite and a temporary objetivos.json.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter import objetivos as objetivos_mod
from leadhunter.models import Base, Contacto, Diagnostico, EstadoLead, Fuente, Lead
from leadhunter.objetivos import Objetivo
from leadhunter.web import app as app_mod
from leadhunter.web import crear_app

CAJA = [-33.71, -59.69, -33.66, -59.64]
PENDIENTE = [-33.71, -59.69, -33.70, -59.68]


@pytest.fixture
def cliente(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Sesion = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", Sesion)
    monkeypatch.setattr(objetivos_mod, "ARCHIVO", tmp_path / "objetivos.json")
    objetivos_mod.guardar(
        [
            Objetivo(
                ciudad="San Pedro",
                caja=CAJA,
                ultimo_modo="zona",
                zona_pendiente=[PENDIENTE],
            ),
            Objetivo(ciudad="Baradero"),
            # Swept by zone before places were saved: no box, pending cells.
            Objetivo(ciudad="Ramallo", ultimo_modo="zona", zona_pendiente=[PENDIENTE]),
        ]
    )
    with TestClient(crear_app()) as c:
        yield c


def _lead(s, **kw) -> Lead:
    base = dict(
        fuente=Fuente.GOOGLE,
        place_id="pid-1",
        nombre="Full Gym",
        rubro="gimnasio",
        ciudad="San Pedro",
        estado=EstadoLead.AUDITADO,
        diagnostico=Diagnostico.SOLO_REDES,
        lat=-33.68,
        lon=-59.66,
    )
    lead = Lead(**{**base, **kw})
    s.add(lead)
    return lead


def test_el_mapa_trae_solo_los_leads_con_coordenadas(cliente):
    with db.sesion() as s:
        _lead(s)
        _lead(s, place_id="pid-2", nombre="Sin ubicación", lat=None, lon=None)

    d = cliente.get("/api/mapa").json()

    assert d["total"] == 1
    assert d["recortado"] is False
    [l] = d["leads"]
    assert l["nombre"] == "Full Gym"
    assert (l["lat"], l["lon"]) == (-33.68, -59.66)
    assert l["rubro_etiqueta"]
    assert "id" in l and "puntaje" in l and l["diagnostico"] == "SOLO_REDES"


def test_el_mapa_usa_los_filtros_del_explorador(cliente):
    with db.sesion() as s:
        _lead(s)
        _lead(s, place_id="pid-2", nombre="Otro", ciudad="Baradero")
        _lead(s, place_id="pid-3", nombre="Nuevo", estado=EstadoLead.NUEVO)

    d = cliente.get("/api/mapa", params={"ciudad": "San Pedro", "estado": "AUDITADO"}).json()

    assert [l["nombre"] for l in d["leads"]] == ["Full Gym"]


def test_el_mapa_avisa_cuando_recorta(cliente, monkeypatch):
    monkeypatch.setattr(app_mod, "TOPE_MAPA", 1)
    with db.sesion() as s:
        _lead(s)
        _lead(s, place_id="pid-2", nombre="Otro")

    d = cliente.get("/api/mapa").json()

    assert len(d["leads"]) == 1
    assert d["total"] == 2
    assert d["recortado"] is True


def test_el_mapa_trae_la_zona_y_las_celdas_que_faltan(cliente):
    d = cliente.get("/api/mapa", params={"ciudad": "San Pedro"}).json()

    assert d["zonas"] == [
        {"ciudad": "San Pedro", "caja": CAJA, "modo": "zona", "pendientes": [PENDIENTE]}
    ]


def test_sin_ciudad_el_mapa_trae_todas_las_zonas_conocidas(cliente):
    """A city never located and never swept by zone has nothing to draw."""
    d = cliente.get("/api/mapa").json()

    assert [z["ciudad"] for z in d["zonas"]] == ["San Pedro", "Ramallo"]


def test_una_zona_sin_caja_igual_muestra_lo_que_falta(cliente):
    d = cliente.get("/api/mapa", params={"ciudad": "Ramallo"}).json()

    assert d["zonas"] == [
        {"ciudad": "Ramallo", "caja": None, "modo": "zona", "pendientes": [PENDIENTE]}
    ]


def test_los_leads_del_explorador_traen_sus_coordenadas(cliente):
    with db.sesion() as s:
        _lead(s)

    [l] = cliente.get("/api/leads").json()["items"]

    assert (l["lat"], l["lon"]) == (-33.68, -59.66)


def test_cada_punto_del_mapa_trae_lo_mismo_que_la_lista(cliente):
    """S7: the marker's card shows the phone, WhatsApp and the profiles."""
    with db.sesion() as s:
        lead = _lead(
            s,
            direccion="Mitre 123",
            detalle_diagnostico={"redes": {"instagram": "https://instagram.com/fullgym"}},
        )
        lead.contacto = Contacto(telefono_e164="+5493329123456", es_movil=True)

    [punto] = cliente.get("/api/mapa").json()["leads"]
    [fila] = cliente.get("/api/leads").json()["items"]

    assert punto == fila
    assert punto["telefono"] == "+5493329123456"
    assert punto["whatsapp"] == "https://wa.me/5493329123456"
    assert punto["red_instagram"]["usuario"] == "fullgym"
    assert punto["direccion"] == "Mitre 123"


def test_el_mapa_es_una_seccion_aparte_y_prospectos_ya_no_lo_tiene(cliente):
    """S5: its own page in the navigation; Prospectos keeps only the list."""
    import re

    html = cliente.get("/").text
    prospectos = re.search(
        r'<section class="pagina" id="pg-prospectos">(.*?)</section>', html, re.S
    )
    mapa = re.search(r'<section class="pagina" id="pg-mapa">(.*?)</section>', html, re.S)

    assert mapa and 'id="mapaGrande"' in mapa.group(1)
    assert 'id="mCiudad"' in mapa.group(1) and 'id="mLista"' in mapa.group(1)
    assert "mapa" not in prospectos.group(1).lower()


def test_el_mapa_explica_que_significan_el_recuadro_y_los_cuadros_grises(cliente):
    """S10: a small legend says what the zone outline and the grey cells mean."""
    import re

    html = cliente.get("/").text
    mapa = re.search(r'<section class="pagina" id="pg-mapa">(.*?)</section>', html, re.S)

    assert 'id="mZona"' in mapa.group(1)
    assert "faltan barrer" in html and "barrida entera" in html
    # S11.8: the parts are "zonas"; the outline is the city's limit.
    assert "Límite de la ciudad" in html and "Zona de la ciudad" not in html
    assert "partes que faltan" not in html and "celdas miradas" not in html
    # S11.6: the dot colours are explained.
    assert "80 o más" in html and "60 a 79" in html and "menos de 60" in html


def test_cada_numero_dice_que_cuenta_y_la_ciudad_sin_terminar_lo_dice(cliente):
    """S11.7 and S11.8."""
    html = cliente.get("/").text

    assert "prospectos en el mapa" in html
    assert "Faltan zonas por terminar" in html and "'en curso'" not in html


def test_ver_en_el_mapa_solo_en_prospectos(cliente):
    """S11.3: the map only shows prospects, so only they get the link."""
    html = cliente.get("/").text

    assert "l.lat != null && l.estado === 'AUDITADO'" in html


def test_la_primera_ventana_dice_por_donde_empezar_y_lleva_a_barrer(cliente):
    """S11.9."""
    html = cliente.get("/").text

    assert "Para empezar" in html and "Entendido" in html
    assert "location.hash = 'barrido'" in html
