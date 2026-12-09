"""A new install: a local database by default, and tables created on start."""

import threading

import pytest
from sqlalchemy import create_engine, inspect

from leadhunter import db
from leadhunter.config import RAIZ, Config, get_config


@pytest.fixture
def env_vacio(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    monkeypatch.setitem(Config.model_config, "env_file", env)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    get_config.cache_clear()
    yield
    get_config.cache_clear()


def test_sin_base_configurada_usa_un_archivo_local(env_vacio):
    """Nothing to create: the base is a file next to the project."""
    assert get_config().database_url == f"sqlite:///{RAIZ / 'leadhunter.db'}"


def test_una_database_url_vacia_tambien_usa_el_archivo_local(env_vacio, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    get_config.cache_clear()
    assert get_config().database_url == f"sqlite:///{RAIZ / 'leadhunter.db'}"


def test_con_database_url_usa_esa_base(env_vacio, monkeypatch):
    """Supabase, or any Postgres, when the owner configures it."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:clave@host:5432/postgres")
    get_config.cache_clear()
    assert get_config().database_url == "postgresql+psycopg://u:clave@host:5432/postgres"


@pytest.fixture
def base_sqlite_vacia(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'nueva.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_config.cache_clear()
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_Sesion", None)
    yield url
    get_config.cache_clear()


def test_preparar_base_crea_las_tablas_en_una_base_vacia(base_sqlite_vacia):
    db.preparar_base()

    tablas = set(inspect(create_engine(base_sqlite_vacia)).get_table_names())
    assert {"leads", "contactos", "uso_api", "alembic_version"} <= tablas


def test_preparar_base_dos_veces_no_rompe_nada(base_sqlite_vacia):
    db.preparar_base()
    db.preparar_base()

    tablas = set(inspect(create_engine(base_sqlite_vacia)).get_table_names())
    assert "leads" in tablas


def test_el_servicio_prepara_la_base_antes_de_arrancar(monkeypatch):
    from typer.testing import CliRunner

    from leadhunter import orquestador
    from leadhunter.cli import app

    orden: list[str] = []
    monkeypatch.setattr(db, "preparar_base", lambda: orden.append("base"))

    class ServicioFalso:
        def correr(self) -> None:
            orden.append("servicio")

    monkeypatch.setattr(orquestador, "Servicio", ServicioFalso)

    resultado = CliRunner().invoke(app, ["servicio"])

    assert resultado.exit_code == 0, resultado.output
    assert orden == ["base", "servicio"]


def test_la_base_local_aguanta_escrituras_a_la_vez(base_sqlite_vacia):
    """The service writes from several places at once (website reviews in
    parallel, the panel, a sweep). SQLite has one writer at a time: the others
    must wait their turn instead of failing with "database is locked"."""
    from sqlalchemy import text

    db.preparar_base()
    with db.get_engine().connect() as c:
        assert c.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert c.execute(text("PRAGMA busy_timeout")).scalar() >= 30_000

    errores: list[BaseException] = []

    def escribir(n: int) -> None:
        try:
            for i in range(25):
                with db.sesion() as s:
                    db.registrar_uso(s, "google", 1)
                db.set_ajuste(f"prueba-{n}", str(i))
        except BaseException as e:  # noqa: BLE001 - the test reports it
            errores.append(e)

    hilos = [threading.Thread(target=escribir, args=(n,)) for n in range(8)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()

    assert errores == []
    with db.sesion() as s:
        assert db.consumo_hoy(s, "google") == 200
