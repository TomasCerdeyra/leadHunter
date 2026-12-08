"""Cortafuegos de cuota: tope diario y tope mensual de Google.

El mensual sale de los términos de Google: los campos que necesitamos caen en el
SKU Enterprise, con 1.000 requests gratis por mes. Se corta antes (900 por
defecto) para tener margen.
"""

from datetime import date

import httpx
import pytest
import respx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter.cuota import ControlDeCuota, CuotaAgotada
from leadhunter.models import Base, UsoApi
from leadhunter.prospeccion.base import Zona
from leadhunter.prospeccion.google_places import ENDPOINT, ProveedorGooglePlaces
from leadhunter.prospeccion.rubros import buscar_rubro


@pytest.fixture
def base(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    return engine


def _cargar_uso(fecha: str, requests: int, proveedor: str = "google") -> None:
    with db.sesion() as s:
        s.add(UsoApi(fecha=fecha, proveedor=proveedor, requests=requests))


def _mes_anterior(hoy: date) -> str:
    anio, mes = (hoy.year, hoy.month - 1) if hoy.month > 1 else (hoy.year - 1, 12)
    return f"{anio:04d}-{mes:02d}-15"


def _dia_de_este_mes_que_no_es_hoy(hoy: date) -> str:
    dia = 1 if hoy.day != 1 else 2
    return hoy.replace(day=dia).isoformat()


# ------------------------------------------------------------ tope mensual


def test_con_el_mes_en_el_tope_verificar_corta(base):
    hoy = date.today()
    # Repartido en días distintos: ningún día solo llega al tope diario.
    _cargar_uso(hoy.isoformat(), 5)
    _cargar_uso(_dia_de_este_mes_que_no_es_hoy(hoy), 5)
    cuota = ControlDeCuota("google", cuota_diaria=200, cuota_mensual=10)

    with pytest.raises(CuotaAgotada, match="mensual"):
        cuota.verificar()


def test_el_uso_del_mes_anterior_no_cuenta(base):
    hoy = date.today()
    _cargar_uso(_mes_anterior(hoy), 500)
    cuota = ControlDeCuota("google", cuota_diaria=200, cuota_mensual=10)

    assert cuota.verificar() == 0


def test_el_uso_de_otro_proveedor_no_cuenta(base):
    _cargar_uso(date.today().isoformat(), 50, proveedor="otro")
    cuota = ControlDeCuota("google", cuota_diaria=200, cuota_mensual=10)

    assert cuota.verificar() == 0


@respx.mock
async def test_con_el_mes_agotado_no_sale_ningun_request(base):
    _cargar_uso(date.today().isoformat(), 10)
    ruta = respx.post(ENDPOINT).mock(return_value=httpx.Response(200, json={"places": []}))
    proveedor = ProveedorGooglePlaces(api_key="clave-de-prueba")
    proveedor._cuota = ControlDeCuota("google", cuota_diaria=200, cuota_mensual=10)
    zona = Zona("Pueblo", -35.0, -58.0, -34.99, -57.99)

    try:
        with pytest.raises(CuotaAgotada, match="mensual"):
            await proveedor.buscar(buscar_rubro("gimnasio"), zona)
    finally:
        await proveedor.cerrar()

    assert ruta.call_count == 0


@respx.mock
async def test_un_barrido_cortado_por_el_mes_conserva_lo_que_junto(base):
    """El tope llega en el medio: lo que ya se encontró no se pierde."""
    _cargar_uso(date.today().isoformat(), 9)
    ruta = respx.post(ENDPOINT).mock(
        return_value=httpx.Response(
            200,
            json={"places": [{"id": "g1", "displayName": {"text": "Uno"}}]},
        )
    )
    proveedor = ProveedorGooglePlaces(api_key="clave-de-prueba")
    proveedor._cuota = ControlDeCuota("google", cuota_diaria=200, cuota_mensual=10)
    zona = Zona("Pueblo", -35.0, -58.0, -34.99, -57.99)

    try:
        negocios = await proveedor.buscar(None, zona)
    finally:
        await proveedor.cerrar()

    assert ruta.call_count == 1
    assert [n.place_id for n in negocios] == ["g1"]


# ------------------------------------------------- tope diario (como antes)


def test_el_tope_diario_sigue_cortando(base):
    _cargar_uso(date.today().isoformat(), 200)
    cuota = ControlDeCuota("google", cuota_diaria=200, cuota_mensual=900)

    with pytest.raises(CuotaAgotada, match="Cuota diaria de google agotada"):
        cuota.verificar()


def test_sin_tope_mensual_se_comporta_como_antes(base):
    _cargar_uso(date.today().isoformat(), 199)
    cuota = ControlDeCuota("google", cuota_diaria=200)

    assert cuota.verificar() == 199
