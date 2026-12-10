"""The panel's "Barrido" section: launch a budgeted Google sweep and follow it.

The real sweep is replaced by a fake held by a semaphore: it is the only way to
test "runs in the background" and "one at a time" without waiting on Google.
"""

import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter import objetivos as objetivos_mod
from leadhunter.config import get_config
from leadhunter.objetivos import Objetivo
from leadhunter.prospeccion import barrido
from leadhunter.web import barrido as barrido_web
from leadhunter.web import crear_app


def _motor():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base = __import__("leadhunter.models", fromlist=["Base"]).Base
    Base.metadata.create_all(engine)
    return engine


def _enchufar(monkeypatch, tmp_path, engine, clave="clave-de-prueba"):
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(objetivos_mod, "ARCHIVO", tmp_path / "objetivos.json")
    objetivos_mod.guardar(
        [
            Objetivo(
                ciudad="La Plata",
                rubros_completos=["almacen"],
                en_curso={"gimnasio": 3},
                celdas=12,
                leads_totales=40,
                ultima_corrida="2026-11-10T10:00:00",
                ultimos_rubros=["gimnasio"],
            )
        ]
    )
    monkeypatch.setattr(barrido_web, "BARRIDO", barrido_web.nuevo_registro())
    c = get_config()
    monkeypatch.setattr(c, "google_maps_api_key", clave)
    monkeypatch.setattr(c, "google_cuota_mensual", 900)
    monkeypatch.setattr(c, "google_cuota_diaria", 200)


@pytest.fixture
def cliente(tmp_path, monkeypatch):
    _enchufar(monkeypatch, tmp_path, _motor())
    with TestClient(crear_app()) as c:
        yield c


@pytest.fixture
def cliente_sqlite_en_archivo(tmp_path, monkeypatch):
    """The local base as an install really uses it: a file, one connection per
    session and BEGIN IMMEDIATE. StaticPool shares one connection and hides
    two sessions waiting on each other."""
    engine = db._engine_sqlite(f"sqlite:///{tmp_path / 'local.db'}")
    __import__("leadhunter.models", fromlist=["Base"]).Base.metadata.create_all(engine)
    _enchufar(monkeypatch, tmp_path, engine)
    with TestClient(crear_app()) as c:
        yield c


@pytest.fixture
def sin_key(tmp_path, monkeypatch):
    _enchufar(monkeypatch, tmp_path, _motor(), clave="")
    with TestClient(crear_app()) as c:
        yield c


@pytest.fixture
def barrido_lento(monkeypatch):
    soltar = threading.Event()
    pedidos = []

    async def falso(
        ciudad, presupuesto, rubros=None, informar=None, parametros=None, modo="rubros"
    ):
        pedidos.append((ciudad, presupuesto, list(rubros or []), modo))
        if informar:
            informar("Carnicerías · celda 1/12")
        soltar.wait(5)
        return barrido.ResultadoBarrido(
            ciudad=ciudad, requests=presupuesto, nuevos=2, mensaje="Listo"
        )

    monkeypatch.setattr(barrido, "barrer_ciudad", falso)
    yield soltar, pedidos
    soltar.set()


def _esperar(cliente, corriendo: bool):
    for _ in range(200):
        if cliente.get("/api/barrido/estado").json()["corriendo"] is corriendo:
            return
        time.sleep(0.01)
    raise AssertionError("the sweep never changed state")


def test_largar_un_barrido_corre_en_segundo_plano(cliente, barrido_lento):
    soltar, pedidos = barrido_lento

    r = cliente.post(
        "/api/barrido", json={"ciudad": "La Plata", "presupuesto": 50, "rubros": ["gimnasio"]}
    )

    assert r.status_code == 202
    _esperar(cliente, True)
    estado = cliente.get("/api/barrido/estado").json()
    assert "La Plata" in estado["nombre"]
    assert estado["detalle"] == "Carnicerías · celda 1/12"
    # Without `modo` it is the rubro sweep, as before.
    assert pedidos == [("La Plata", 50, ["gimnasio"], "rubros")]

    soltar.set()
    _esperar(cliente, False)
    assert cliente.get("/api/barrido/estado").json()["resultado"]["titulo"] == "Listo"


def test_largar_un_barrido_con_la_base_local_en_archivo_no_se_traba(
    cliente_sqlite_en_archivo, barrido_lento
):
    """Regression: the budget was read inside the session that checks the
    base, so with the local SQLite base the request waited 30 s on itself and
    failed with "database is locked"."""
    inicio = time.monotonic()

    r = cliente_sqlite_en_archivo.post(
        "/api/barrido", json={"ciudad": "La Plata", "presupuesto": 50, "rubros": ["gimnasio"]}
    )

    assert r.status_code == 202, r.text
    assert time.monotonic() - inicio < 5
    _esperar(cliente_sqlite_en_archivo, True)
    barrido_lento[0].set()
    _esperar(cliente_sqlite_en_archivo, False)


def test_un_segundo_barrido_mientras_corre_otro_se_rechaza(cliente, barrido_lento):
    cliente.post("/api/barrido", json={"ciudad": "La Plata", "presupuesto": 50})
    _esperar(cliente, True)

    r = cliente.post("/api/barrido", json={"ciudad": "La Plata", "presupuesto": 10})

    assert r.status_code == 409
    assert "ya hay un barrido" in r.json()["detail"].lower()


def test_el_progreso_trae_las_ciudades_y_el_uso_del_mes(cliente):
    with db.sesion() as s:
        db.registrar_uso(s, "google", 30)

    d = cliente.get("/api/barrido").json()

    assert d["google"]["habilitado"] is True
    assert d["uso"]["mes"] == {"usados": 30, "tope": 900, "quedan": 870}
    assert d["uso"]["hoy"] == {"usados": 30, "tope": 200, "quedan": 170}
    fila = next(c for c in d["ciudades"] if c["ciudad"] == "La Plata")
    assert fila["rubros_completos"] == 1
    assert fila["rubros_total"] == len(d["rubros"])
    assert fila["en_curso"] == [
        {"rubro": "gimnasio", "etiqueta": "Gimnasios", "celda": 3, "celdas": 12}
    ]
    assert fila["leads"] == 40
    assert fila["ultima_corrida"] == "2026-11-10T10:00:00"
    assert fila["ultimos_rubros"] == ["gimnasio"]
    assert d["corrida"]["corriendo"] is False


def test_una_seleccion_ya_barrida_contesta_sin_largar_nada(cliente, barrido_lento):
    _, pedidos = barrido_lento

    r = cliente.post(
        "/api/barrido", json={"ciudad": "La Plata", "presupuesto": 50, "rubros": ["almacen"]}
    )

    assert r.status_code == 200
    assert r.json()["lanzado"] is False
    assert "ya" in r.json()["mensaje"].lower()
    assert pedidos == []


def test_un_presupuesto_invalido_se_rechaza(cliente):
    r = cliente.post("/api/barrido", json={"ciudad": "La Plata", "presupuesto": 0})
    assert r.status_code == 400


def test_reiniciar_borra_el_progreso_de_la_ciudad(cliente):
    r = cliente.post("/api/barrido/reiniciar", json={"ciudad": "La Plata"})

    assert r.status_code == 200
    o = objetivos_mod.cargar()[0]
    assert o.rubros_completos == [] and o.en_curso == {}
    assert o.leads_totales == 40


def test_sin_api_key_el_formulario_dice_por_que(sin_key, barrido_lento):
    _, pedidos = barrido_lento

    d = sin_key.get("/api/barrido").json()
    assert d["google"]["habilitado"] is False
    assert "GOOGLE_MAPS_API_KEY" in d["google"]["motivo"]

    r = sin_key.post("/api/barrido", json={"ciudad": "La Plata", "presupuesto": 10})
    assert r.status_code == 400
    assert "GOOGLE_MAPS_API_KEY" in r.json()["detail"]
    assert pedidos == []


def test_con_la_base_caida_el_progreso_contesta_igual(tmp_path, monkeypatch):
    def explota():
        raise sqlite3.OperationalError("connection failed")

    _enchufar(monkeypatch, tmp_path, create_engine("sqlite://", creator=explota))
    with TestClient(crear_app()) as c:
        d = c.get("/api/barrido").json()

    assert d["uso"] is None
    assert [x["ciudad"] for x in d["ciudades"]] == ["La Plata"]


def test_el_panel_tiene_la_seccion_de_barrido(cliente):
    html = cliente.get("/").text
    assert 'id="pg-barrido"' in html


# --- the sweep reviews the websites of what it brought ----------------------


@pytest.fixture
def barrido_rapido(monkeypatch):
    def armar(nuevos: int):
        async def falso(
            ciudad, presupuesto, rubros=None, informar=None, parametros=None, modo="rubros"
        ):
            return barrido.ResultadoBarrido(
                ciudad=ciudad, requests=3, nuevos=nuevos, mensaje="Listo"
            )

        monkeypatch.setattr(barrido, "barrer_ciudad", falso)

    return armar


@pytest.fixture
def auditoria_falsa(monkeypatch):
    from leadhunter.auditoria import proceso
    from leadhunter.auditoria.proceso import ResumenAuditoria

    llamadas = []

    async def falsa(limite=50, concurrencia=8):
        llamadas.append(limite)
        if falsa.error:
            raise RuntimeError(falsa.error)
        return ResumenAuditoria(procesados=5, vendibles=3)

    falsa.error = None
    monkeypatch.setattr(proceso, "auditar_pendientes", falsa)
    return falsa, llamadas


def test_al_terminar_el_barrido_se_revisan_las_webs_de_los_nuevos(
    cliente, barrido_rapido, auditoria_falsa
):
    barrido_rapido(nuevos=5)
    _, llamadas = auditoria_falsa

    assert (
        cliente.post("/api/barrido", json={"ciudad": "La Plata", "presupuesto": 5}).status_code
        == 202
    )
    _esperar(cliente, False)

    assert len(llamadas) == 1 and llamadas[0] >= 5
    resultado = cliente.get("/api/barrido/estado").json()["resultado"]
    assert resultado["titulo"] == "Listo"
    assert any("webs revisadas: 5" in d.lower() for d in resultado["detalle"])


def test_un_barrido_sin_negocios_nuevos_no_revisa_nada(cliente, barrido_rapido, auditoria_falsa):
    barrido_rapido(nuevos=0)
    _, llamadas = auditoria_falsa

    cliente.post("/api/barrido", json={"ciudad": "La Plata", "presupuesto": 5})
    _esperar(cliente, False)

    assert llamadas == []


def test_si_la_revision_falla_el_barrido_igual_queda_hecho(
    cliente, barrido_rapido, auditoria_falsa
):
    barrido_rapido(nuevos=2)
    falsa, _ = auditoria_falsa
    falsa.error = "sin red"

    cliente.post("/api/barrido", json={"ciudad": "La Plata", "presupuesto": 5})
    _esperar(cliente, False)

    resultado = cliente.get("/api/barrido/estado").json()["resultado"]
    assert resultado["titulo"] == "Listo"
    assert any("leadhunter auditar" in d for d in resultado["detalle"])


def test_un_barrido_por_zona_tambien_revisa_las_webs_de_los_nuevos(
    cliente, barrido_rapido, auditoria_falsa
):
    barrido_rapido(nuevos=4)
    _, llamadas = auditoria_falsa

    r = cliente.post("/api/barrido", json={"ciudad": "La Plata", "presupuesto": 5, "modo": "zona"})

    assert r.status_code == 202
    _esperar(cliente, False)
    assert len(llamadas) == 1 and llamadas[0] >= 4


def test_el_formulario_ofrece_toda_la_zona_marcada_por_defecto(cliente):
    html = cliente.get("/").text

    assert '<input type="radio" name="bModo" value="zona" checked>' in html
    assert '<input type="radio" name="bModo" value="rubros">' in html
