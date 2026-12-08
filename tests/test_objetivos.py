"""Tests del registro de ciudades barridas.

Desde que la prospección es manual (S12) no hay rotación, cooldown ni
expansión automática: `objetivos.json` es el registro de qué ciudades se
barrieron y hasta dónde llegó cada una.
"""

import pytest

from leadhunter import objetivos as mod
from leadhunter.objetivos import Objetivo


@pytest.fixture(autouse=True)
def archivo_temporal(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "ARCHIVO", tmp_path / "objetivos.json")
    return tmp_path / "objetivos.json"


def test_ya_no_hay_rotacion_ni_expansion_automatica():
    for nombre in ("proximo", "expandir", "forzar_proximo", "DIAS_COOLDOWN"):
        assert not hasattr(mod, nombre), nombre
    assert not hasattr(Objetivo("La Plata"), "disponible")


def test_sin_archivo_arranca_vacio():
    """Las ciudades aparecen cuando el dueño las barre, no antes."""
    assert mod.cargar() == []


def test_registrar_un_barrido_acumula_y_guarda_el_avance():
    mod.guardar([Objetivo("La Plata", leads_totales=10)])

    mod.registrar_barrido(
        "la plata",
        5,
        terminados=["almacen"],
        avance={"rubro": "gimnasio", "celda": 7},
        seleccion=["almacen", "gimnasio"],
        celdas=20,
        requests=40,
    )

    o = mod.cargar()[0]
    assert o.leads_totales == 15
    assert o.ultima_corrida is not None
    assert o.rubros_completos == ["almacen"]
    assert o.en_curso == {"gimnasio": 7}
    assert o.celdas == 20
    assert o.ultimos_rubros == ["almacen", "gimnasio"]


def test_terminar_un_rubro_a_medias_lo_saca_de_en_curso():
    mod.guardar([Objetivo("La Plata", en_curso={"gimnasio": 7})])

    mod.registrar_barrido("La Plata", 1, terminados=["gimnasio"], avance=None, seleccion=[])

    o = mod.cargar()[0]
    assert o.en_curso == {}
    assert o.rubros_completos == ["gimnasio"]


def test_el_historial_no_crece_para_siempre():
    mod.guardar([Objetivo("La Plata")])
    for _ in range(15):
        mod.registrar_barrido("La Plata", 1, terminados=[], avance=None, seleccion=[])
    assert len(mod.cargar()[0].historial) <= 10


def test_asegurar_agrega_una_ciudad_nueva_una_sola_vez():
    mod.asegurar("Berisso")
    mod.asegurar("  berisso ")

    assert [o.ciudad for o in mod.cargar()] == ["Berisso"]


def test_reiniciar_una_ciudad_que_no_existe_avisa():
    with pytest.raises(ValueError):
        mod.reiniciar_progreso("Marte")
