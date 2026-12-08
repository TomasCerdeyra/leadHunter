"""Tests de la detección de cadenas.

El costo de un falso positivo es alto: descartar a un local independiente porque
se llama parecido a una franquicia es perder un cliente real. Por eso hay tantos
tests de lo que NO tiene que marcarse.
"""

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from leadhunter import db
from leadhunter.cadenas import detectar_cadenas, es_cadena_conocida, normalizar_nombre
from leadhunter.models import Base, Fuente, Lead


@pytest.fixture
def s(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    Sesion = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", Sesion)
    with Sesion() as sesion:
        yield sesion


def _lead(nombre: str, place_id: str) -> Lead:
    return Lead(
        fuente=Fuente.OVERPASS,
        place_id=place_id,
        nombre=nombre,
        rubro="cafeteria",
        ciudad="Palermo",
    )


# --- Normalización --------------------------------------------------------


@pytest.mark.parametrize(
    "a,b",
    [
        ("Café Martínez", "CAFE MARTINEZ"),
        ("Café Martínez - Palermo", "Cafe Martinez"),
        ("Tea Connection (Sucursal 3)", "tea connection"),
        ("Havanna  Belgrano", "havanna"),
    ],
)
def test_las_variantes_del_mismo_nombre_convergen(a: str, b: str):
    assert normalizar_nombre(a) == normalizar_nombre(b)


# --- Lista conocida -------------------------------------------------------


@pytest.mark.parametrize(
    "nombre",
    ["Café Martínez", "Starbucks Coffee", "Havanna", "Le Pain Quotidien", "Tea Connection"],
)
def test_franquicias_conocidas_se_detectan_con_una_sola_sucursal(nombre: str):
    assert es_cadena_conocida(nombre)


@pytest.mark.parametrize(
    "nombre",
    [
        "Lobo Café",
        "MIGUEL Café",
        "La panera rosa",
        "Casa Dingo",
        "Lazy Dog",
        "El Café de la Esquina",
    ],
)
def test_los_locales_independientes_no_se_marcan(nombre: str):
    assert not es_cadena_conocida(nombre), f"{nombre!r} es un lead real, no una cadena"


# --- Detección por repetición --------------------------------------------


def test_tres_sucursales_hacen_una_cadena(s):
    """La cadena local que no está en ninguna lista."""
    for i in range(3):
        s.add(_lead("Rondó Café", f"node/{i}"))
    s.commit()

    detectar_cadenas(s)
    s.commit()

    assert all(l.es_cadena for l in s.scalars(select(Lead)))


def test_dos_sucursales_todavia_no_alcanzan(s):
    """Dos puede ser un local que se mudó o un duplicado de datos."""
    for i in range(2):
        s.add(_lead("Rondó Café", f"node/{i}"))
    s.commit()

    detectar_cadenas(s)
    s.commit()

    assert not any(l.es_cadena for l in s.scalars(select(Lead)))


def test_el_mismo_local_en_dos_fuentes_no_es_cadena(s):
    """Traído por Overpass y por Google es un solo negocio, no dos sucursales."""
    s.add(_lead("Lobo Café", "node/1"))
    google = _lead("Lobo Café", "node/1")
    google.fuente = Fuente.GOOGLE
    s.add(google)
    tercero = _lead("Lobo Café", "node/1")
    tercero.fuente = Fuente.MANUAL
    s.add(tercero)
    s.commit()

    detectar_cadenas(s)
    s.commit()

    assert not any(l.es_cadena for l in s.scalars(select(Lead))), (
        "se contaron filas en vez de place_id distintos"
    )


def test_un_local_solo_nunca_es_cadena(s):
    s.add(_lead("Casa Dingo", "node/1"))
    s.commit()
    detectar_cadenas(s)
    s.commit()
    assert not s.scalar(select(Lead)).es_cadena


def test_la_deteccion_es_idempotente(s):
    for i in range(3):
        s.add(_lead("Rondó Café", f"node/{i}"))
    s.commit()

    assert detectar_cadenas(s) == 3
    s.commit()
    assert detectar_cadenas(s) == 0, "no debe volver a marcar lo ya marcado"


def test_una_sucursal_nueva_convierte_en_cadena_a_las_anteriores(s):
    """Las sucursales llegan en corridas distintas, a veces con semanas de diferencia."""
    for i in range(2):
        s.add(_lead("Rondó Café", f"node/{i}"))
    s.commit()
    detectar_cadenas(s)
    s.commit()
    assert not any(l.es_cadena for l in s.scalars(select(Lead)))

    s.add(_lead("Rondó Café", "node/2"))
    s.commit()
    detectar_cadenas(s)
    s.commit()

    assert all(l.es_cadena for l in s.scalars(select(Lead)))
