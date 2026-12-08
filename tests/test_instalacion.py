"""A new install: a clear error without a database, and tables created on start."""

import pytest
from sqlalchemy import create_engine, inspect

from leadhunter import db
from leadhunter.config import Config, get_config


@pytest.fixture
def env_vacio(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    monkeypatch.setitem(Config.model_config, "env_file", env)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    get_config.cache_clear()
    yield
    get_config.cache_clear()


def test_sin_base_configurada_explica_que_hacer(env_vacio):
    with pytest.raises(SystemExit) as error:
        get_config()
    texto = str(error.value)
    assert "DATABASE_URL" in texto
    assert ".env.example" in texto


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
