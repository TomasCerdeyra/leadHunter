"""Expansión geográfica: las ciudades se sugieren en círculos desde `CIUDAD_BASE`.

La cercanía importa para vender: a un negocio de tu zona lo podés visitar y
le podés decir que sos del lugar.
"""

import pytest

from leadhunter import ciudades as mod
from leadhunter.ciudades import CIUDADES, Ciudad, Tamanio, orden_de_exploracion
from leadhunter.config import get_config


@pytest.fixture(autouse=True)
def coords_falsas(monkeypatch):
    """Coordenadas de mentira pero con las distancias relativas reales."""
    monkeypatch.setattr(
        mod,
        "_coordenadas",
        lambda: {
            "Baradero, Buenos Aires": (-33.81, -59.51),
            "San Pedro, Buenos Aires": (-33.68, -59.66),  # ~20 km
            "Zárate, Buenos Aires": (-34.10, -59.02),  # ~55 km
            "La Plata, Buenos Aires": (-34.92, -57.95),  # ~200 km
            "Salta, Salta": (-24.79, -65.41),  # ~1.400 km
        },
    )
    get_config.cache_clear()
    yield
    get_config.cache_clear()


def test_baradero_y_san_pedro_estan_en_el_catalogo():
    """Faltaban las dos: Baradero es donde vive y San Pedro está a media hora."""
    nombres = {c.nombre for c in CIUDADES}

    assert "Baradero" in nombres
    assert "San Pedro" in nombres


def test_se_expande_de_la_mas_cerca_a_la_mas_lejos(monkeypatch):
    monkeypatch.setenv("CIUDAD_BASE", "Baradero")
    get_config.cache_clear()

    orden = [
        c.nombre
        for c in orden_de_exploracion()
        if c.nombre in {"Baradero", "San Pedro", "Zárate", "La Plata", "Salta"}
    ]

    assert orden == ["Baradero", "San Pedro", "Zárate", "La Plata", "Salta"]


def test_la_cercania_le_gana_al_tamanio(monkeypatch):
    """San Pedro es un pueblo y Salta una capital; igual va primero San Pedro."""
    monkeypatch.setenv("CIUDAD_BASE", "Baradero")
    get_config.cache_clear()

    orden = [c.nombre for c in orden_de_exploracion()]

    assert orden.index("San Pedro") < orden.index("Salta")


def test_sin_ciudad_base_vuelve_al_orden_por_tamanio(monkeypatch):
    monkeypatch.setenv("CIUDAD_BASE", "")
    get_config.cache_clear()

    orden = orden_de_exploracion()

    assert orden[0].tamanio is Tamanio.GRANDE


def test_una_ciudad_base_que_no_existe_no_rompe_nada(monkeypatch):
    """Un typo en el .env no puede dejar al agente sin poder expandirse."""
    monkeypatch.setenv("CIUDAD_BASE", "Barradero")  # con dos erres
    get_config.cache_clear()

    orden = orden_de_exploracion()

    assert len(orden) == len(CIUDADES)


def test_las_ciudades_sin_coordenadas_van_al_final(monkeypatch):
    """Sin coordenadas no se sabe si está cerca; adelantarla sería inventar."""
    monkeypatch.setenv("CIUDAD_BASE", "Baradero")
    get_config.cache_clear()
    monkeypatch.setattr(
        mod,
        "CIUDADES",
        [
            Ciudad("Baradero", "Buenos Aires", Tamanio.CHICA),
            Ciudad("Salta", "Salta", Tamanio.GRANDE),
            Ciudad("Desconocida", "Buenos Aires", Tamanio.CHICA),
        ],
    )

    orden = [c.nombre for c in orden_de_exploracion()]

    assert orden[-1] == "Desconocida"


def test_todas_las_ciudades_tienen_coordenadas_guardadas():
    """Si alguien agrega una ciudad y no corre `ubicar-ciudades`, se queda atrás
    en la expansión sin que nada avise. Este test es ese aviso."""
    # Se lee el archivo directo y no `_coordenadas()`, que la fixture de arriba
    # tiene mockeada con datos de prueba.
    import json

    coords = json.loads(mod.ARCHIVO_COORDS.read_text(encoding="utf-8"))
    sin_ubicar = [c.nombre for c in CIUDADES if c.consulta not in coords]

    assert not sin_ubicar, (
        f"Sin coordenadas: {sin_ubicar}. Corré `uv run leadhunter ubicar-ciudades`."
    )
