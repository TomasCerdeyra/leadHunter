"""Google Places como fuente principal: barrido de la ciudad rubro por rubro.

Google no tiene un "dame todo lo que hay en esta caja": cada búsqueda es por
texto y tipo. Así que barrer la ciudad es recorrer el catálogo de rubros, y cada
resultado ya sabe de qué rubro vino.
"""

import json

import httpx
import pytest
import respx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter.cuota import ControlDeCuota
from leadhunter.models import Base, Lead, Vitalidad
from leadhunter.prospeccion import motor, rubros
from leadhunter.prospeccion.base import Zona
from leadhunter.prospeccion.google_places import ENDPOINT, ProveedorGooglePlaces


@pytest.fixture
def base(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    return engine


@pytest.fixture
def catalogo_chico(monkeypatch):
    """Dos rubros alcanzan para probar el recorrido y el duplicado."""
    chico = {k: rubros.RUBROS[k] for k in ("carniceria", "almacen")}
    monkeypatch.setattr(rubros, "RUBROS", chico)
    return chico


@pytest.fixture
def sin_geocoding(monkeypatch):
    async def falsa(ciudad, pais="AR"):
        return Zona(ciudad, -35.0, -58.0, -34.99, -57.99)

    monkeypatch.setattr(motor, "geocodificar", falsa)


def _place(pid, nombre, estado="OPERATIONAL", tel="+54 221 123-4567"):
    return {
        "id": pid,
        "displayName": {"text": nombre},
        "internationalPhoneNumber": tel,
        "businessStatus": estado,
    }


def _respuestas_por_consulta(por_consulta: dict[str, list[dict]]):
    def responder(request: httpx.Request) -> httpx.Response:
        cuerpo = json.loads(request.content)
        return httpx.Response(200, json={"places": por_consulta.get(cuerpo["textQuery"], [])})

    return responder


def _proveedor() -> ProveedorGooglePlaces:
    p = ProveedorGooglePlaces(api_key="clave-de-prueba", lado_celda_m=50_000)
    p._cuota = ControlDeCuota("google", cuota_diaria=1000, cuota_mensual=1000)
    return p


@respx.mock
async def test_sin_rubro_recorre_el_catalogo_y_etiqueta_cada_resultado(base, catalogo_chico):
    ruta = respx.post(ENDPOINT).mock(
        side_effect=_respuestas_por_consulta(
            {
                "carnicerías": [_place("c1", "Carnicería Don José"), _place("x1", "Mixto")],
                "almacenes y despensas": [_place("a1", "Almacén Rosa"), _place("x1", "Mixto")],
            }
        )
    )
    proveedor = _proveedor()
    try:
        negocios = await proveedor.buscar(None, Zona("Pueblo", -35.0, -58.0, -34.99, -57.99))
    finally:
        await proveedor.cerrar()

    consultas = [json.loads(c.request.content) for c in ruta.calls]
    assert {(c["textQuery"], c["includedType"]) for c in consultas} == {
        ("carnicerías", "butcher_shop"),
        ("almacenes y despensas", "grocery_store"),
    }
    rubro_de = {n.place_id: n.rubro for n in negocios}
    # El que vino de dos rubros aparece una sola vez, con el primero.
    assert rubro_de == {"c1": "carniceria", "a1": "almacen", "x1": "carniceria"}


@respx.mock
async def test_el_barrido_con_google_guarda_cada_lead_con_su_rubro(
    base, catalogo_chico, sin_geocoding
):
    respx.post(ENDPOINT).mock(
        side_effect=_respuestas_por_consulta(
            {
                "carnicerías": [_place("c1", "Carnicería Don José")],
                "almacenes y despensas": [_place("a1", "Almacén Rosa")],
            }
        )
    )

    resultado = await motor.barrer_zona("Pueblo", proveedor=_proveedor())

    assert resultado.nuevos == 2
    with db.sesion() as s:
        rubro_de = {l.place_id: l.rubro for l in s.scalars(select(Lead))}
    assert rubro_de == {"c1": "carniceria", "a1": "almacen"}


@respx.mock
async def test_el_business_status_se_vuelve_vitalidad(base, catalogo_chico, sin_geocoding):
    respx.post(ENDPOINT).mock(
        side_effect=_respuestas_por_consulta(
            {
                "carnicerías": [
                    _place("abierto", "Abierto", "OPERATIONAL"),
                    _place("temporal", "De vacaciones", "CLOSED_TEMPORARILY"),
                    _place("cerrado", "Cerró para siempre", "CLOSED_PERMANENTLY"),
                ],
            }
        )
    )

    await motor.barrer_zona("Pueblo", proveedor=_proveedor())

    with db.sesion() as s:
        vitalidad = {l.place_id: l.vitalidad for l in s.scalars(select(Lead))}
    assert vitalidad == {
        "abierto": Vitalidad.GOOGLE_ABIERTO,
        "temporal": Vitalidad.GOOGLE_CERRADO,
    }


def test_el_catalogo_completo_se_puede_pedir_a_google():
    """Sin consulta el rubro no se puede pedir; el tipo es opcional (ver tipos_google)."""
    for r in rubros.RUBROS.values():
        assert r.consulta_google, r.clave
    for clave in ("carniceria", "almacen", "barberia", "bar"):
        assert clave in rubros.RUBROS


async def test_la_auditoria_no_pisa_la_vitalidad_de_google(base, monkeypatch):
    """Google dice si el local abre; la auditoría sólo ve la web. Manda Google."""
    from leadhunter.auditoria import proceso as auditoria_proceso
    from leadhunter.auditoria.auditor import ResultadoAuditoria
    from leadhunter.models import Diagnostico, EstadoLead, Fuente

    with db.sesion() as s:
        for pid, vitalidad in (("g", Vitalidad.GOOGLE_CERRADO), ("o", Vitalidad.DESCONOCIDA)):
            s.add(
                Lead(
                    fuente=Fuente.GOOGLE,
                    place_id=pid,
                    nombre=pid,
                    sitio_web="https://ejemplo.com.ar",
                    rubro="carniceria",
                    ciudad="Pueblo",
                    estado=EstadoLead.NUEVO,
                    vitalidad=vitalidad,
                )
            )

    auditado = ResultadoAuditoria(diagnostico=Diagnostico.WEB_OK, detalle={"https": True})

    class _Auditor:
        def __init__(self, *a, **kw):
            pass

        async def auditar(self, web, tel, redes, pais=None):
            return auditado

        async def cerrar(self):
            pass

    monkeypatch.setattr(auditoria_proceso, "Auditor", _Auditor)

    await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        vitalidad = {l.place_id: l.vitalidad for l in s.scalars(select(Lead))}
    assert vitalidad["g"] == Vitalidad.GOOGLE_CERRADO
    # Without Google evidence the audit's verdict is kept, as before.
    assert vitalidad["o"] == auditado.vitalidad
