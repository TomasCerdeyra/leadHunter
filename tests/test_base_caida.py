"""Qué hace el panel cuando la base no responde.

Este archivo existe por un agujero concreto: los 644 tests del panel corrían
siempre contra un SQLite sano, así que ninguno vio venir el día que Supabase
pausó el proyecto por inactividad y los seis endpoints contestaron 500 con la
pantalla en blanco. Acá la base está caída a propósito.

La caída se simula con un `creator` que explota al conectar, y no con una URL
inalcanzable: sin red, sin timeouts y con la misma forma de error que da el
driver de verdad (un `OperationalError` sin `statement`, porque nunca llegó a
correr una consulta).
"""

import sqlite3

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter import objetivos as objetivos_mod
from leadhunter.models import Base
from leadhunter.objetivos import Objetivo
from leadhunter.web import crear_app
from leadhunter.web.estado_base import BaseCaida, _no_responde

# Lo que dice Supabase cuando el proyecto del plan free se pausó y el tenant
# dejó de existir. Copiado tal cual del error que vio el dueño.
FALLA_REAL = "connection failed: FATAL:  (ENOTFOUND) tenant/user postgres.qhggbh not found"


def _motor_caido():
    """Un engine que falla al conectar, como el pooler de un proyecto pausado."""

    def explota():
        raise sqlite3.OperationalError(FALLA_REAL)

    return create_engine("sqlite://", creator=explota)


@pytest.fixture
def sin_base(tmp_path, monkeypatch):
    """El panel con la base caída y los objetivos intactos.

    Los objetivos viven en objetivos.json, no en la base: con la base caída
    tienen que seguir viéndose, que es media pantalla de Configuración.
    """
    engine = _motor_caido()
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(objetivos_mod, "ARCHIVO", tmp_path / "objetivos.json")
    objetivos_mod.guardar([Objetivo(ciudad="Baradero, Buenos Aires")])
    with TestClient(crear_app()) as c:
        yield c


@pytest.fixture
def base_vacia(tmp_path, monkeypatch):
    """El panel con una base sana y sin una sola fila.

    Es el otro lado de la moneda: una base vacía NO es una base caída, y el
    panel tiene que decir cosas distintas.
    """
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(objetivos_mod, "ARCHIVO", tmp_path / "objetivos.json")
    objetivos_mod.guardar([Objetivo(ciudad="Baradero, Buenos Aires")])
    with TestClient(crear_app()) as c:
        yield c


# --- el resumen no se cae -----------------------------------------------


def test_el_resumen_contesta_igual_con_la_base_caida(sin_base):
    """200 y no 500: es el endpoint que pinta el encabezado entero."""
    r = sin_base.get("/api/resumen")
    assert r.status_code == 200


def test_el_resumen_avisa_que_la_base_no_responde(sin_base):
    b = sin_base.get("/api/resumen").json()["base"]
    assert b["disponible"] is False
    assert b["error"] == "base_caida"
    # El detalle y los pasos son lo que hace accionable al cartel: sin ellos el
    # dueño no sabe si tiene que llamar a un programador o entrar a Supabase.
    assert "ENOTFOUND" in b["detalle"]
    assert any("supabase" in paso.lower() for paso in b["que_hacer"])
    assert any("DATABASE_URL" in paso for paso in b["que_hacer"])


def test_lo_que_no_sale_de_la_base_se_sigue_viendo(sin_base):
    """Proveedor y objetivos salen del .env y del JSON."""
    d = sin_base.get("/api/resumen").json()
    assert d["agente"]["proveedor"]
    assert d["trabajo"]["objetivos_totales"] == 1
    assert d["actividad"] is not None


def test_los_numeros_de_la_base_viajan_en_null_y_no_en_cero(sin_base):
    """0 es "la base contestó y no hay nada". Con la base caída no se sabe."""
    d = sin_base.get("/api/resumen").json()
    assert d["embudo"] is None
    assert d["cola"] is None
    assert d["descartados"] is None
    assert d["datos"] is None
    assert d["base"].get("negocios_procesados") is None
    # El interruptor vive en la tabla `ajustes`: sin base no se sabe si está
    # prendido, y decir "apagado" sería inventar.
    assert d["agente"]["encendido"] is None


# --- los demás endpoints: 503 con cuerpo, nunca 500 ----------------------


@pytest.mark.parametrize(
    "url",
    [
        "/api/leads",
        "/api/facetas",
        "/api/rendimiento",
        "/api/informe?ciudad=Baradero",
        "/api/exportar?formato=csv",
    ],
)
def test_los_endpoints_de_base_dan_503_y_no_500(sin_base, url):
    r = sin_base.get(url)
    assert r.status_code == 503, f"{url} contestó {r.status_code}"
    cuerpo = r.json()
    assert cuerpo["error"] == "base_caida"
    assert cuerpo["titulo"]
    assert cuerpo["que_hacer"]


def test_el_interruptor_no_miente_cuando_no_puede_guardar(sin_base):
    """Contestar "ok" sin haber escrito la fila dejaría el panel diciendo
    "encendido" con el agente sin enterarse."""
    r = sin_base.post("/api/agente", json={"encendido": False})
    assert r.status_code == 503
    assert r.json()["error"] == "base_caida"


@pytest.mark.parametrize("url", ["/", "/api/objetivos", "/api/ciudades", "/api/rubros"])
def test_lo_que_no_necesita_base_sigue_andando(sin_base, url):
    assert sin_base.get(url).status_code == 200


def test_se_pueden_editar_los_objetivos_con_la_base_caida(sin_base):
    """Viven en objetivos.json. Que Supabase esté caído no los toca."""
    r = sin_base.patch("/api/objetivos", json={"ciudad": "Baradero, Buenos Aires", "activo": False})
    assert r.status_code == 200
    assert sin_base.get("/api/objetivos").json()[0]["activo"] is False


# --- una base vacía no es una base caída ---------------------------------


def test_la_base_vacia_contesta_normal(base_vacia):
    d = base_vacia.get("/api/resumen").json()
    assert d["base"]["disponible"] is True
    # Diccionario vacío, no None: la base contestó y no hay leads todavía.
    assert d["embudo"] == {}
    assert d["cola"]["por_auditar"] == 0
    assert d["agente"]["encendido"] is True


def test_el_explorador_vacio_no_es_un_error(base_vacia):
    r = base_vacia.get("/api/leads")
    assert r.status_code == 200
    assert r.json()["total"] == 0


# --- la clasificación del error ------------------------------------------


def test_un_error_de_consulta_no_se_disfraza_de_base_caida():
    """ "no such table" es un bug nuestro y tiene que seguir siendo un 500.

    Taparlo con el cartel amable manda al dueño a mirar Supabase, que es
    exactamente el problema que este archivo arregla, pero al revés.
    """
    engine = create_engine("sqlite://")
    with pytest.raises(OperationalError) as e:
        with engine.connect() as c:
            c.execute(text("select * from tabla_que_no_existe"))
    assert _no_responde(e.value) is False


def test_un_fallo_al_conectar_si_es_base_caida():
    engine = _motor_caido()
    with pytest.raises(OperationalError) as e:
        engine.connect()
    assert _no_responde(e.value) is True


def test_el_detalle_no_filtra_la_contrasenia():
    """El detalle se le manda al navegador, y el error de una URL mal escrita
    la incluye entera."""
    caida = BaseCaida(
        ValueError("no se pudo parsear postgresql://postgres:secreto123@host:5432/db")
    )
    assert "secreto123" not in caida.detalle
    assert "***" in caida.detalle
