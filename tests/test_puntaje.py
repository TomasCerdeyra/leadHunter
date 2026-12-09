"""The lead score: how good a business is to call and offer a website.

What is pinned here: each part of `leadhunter/puntaje.py` rewards what we sell
(no website, a way to reach them, alive, with customers), a closed business
never scores high, the score is saved when the lead is created and recomputed
after the audit, and the diagnosis still orders the queues before the score.
"""

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter.auditoria import proceso as auditoria_proceso
from leadhunter.auditoria.auditor import ResultadoAuditoria
from leadhunter.models import Base, Contacto, Diagnostico, EstadoLead, Fuente, Lead, Vitalidad
from leadhunter.prospeccion.base import NegocioCrudo
from leadhunter.puntaje import TOPE_CERRADO, calcular_puntaje

# --------------------------------------------------------------- the formula


def test_el_mejor_lead_posible_da_cien():
    """No website (30) + certain mobile (25) + recent review (25) + 50 reviews (20)."""
    assert (
        calcular_puntaje(
            diagnostico=Diagnostico.SIN_WEB,
            telefono="movil",
            vitalidad=Vitalidad.GOOGLE_ACTIVO,
            cantidad_resenas=50,
        )
        == 100
    )


def test_una_web_que_anda_bien_no_suma_por_necesidad():
    con_web = calcular_puntaje(
        diagnostico=Diagnostico.WEB_OK,
        telefono="movil",
        vitalidad=Vitalidad.GOOGLE_ACTIVO,
        cantidad_resenas=50,
    )
    assert con_web == 70


@pytest.mark.parametrize(
    "diagnostico, puntos",
    [
        (Diagnostico.SIN_WEB, 30),
        (Diagnostico.SOLO_REDES, 30),
        (Diagnostico.WEB_CAIDA, 25),
        (Diagnostico.WEB_VIEJA, 20),
        (Diagnostico.WEB_DEFICIENTE, 15),
        (Diagnostico.WEB_OK, 0),
    ],
)
def test_la_necesidad_de_web_sale_del_diagnostico(diagnostico, puntos):
    # SIN_SENIAL adds 5, nothing else does.
    assert calcular_puntaje(diagnostico=diagnostico, vitalidad=Vitalidad.SIN_SENIAL) == puntos + 5


def test_sin_auditar_la_necesidad_sale_del_campo_web_del_proveedor():
    # DESCONOCIDA adds 5.
    assert calcular_puntaje(tiene_web=False) == 35
    assert calcular_puntaje(tiene_web=True) == 15


@pytest.mark.parametrize(
    "kwargs, puntos",
    [
        (dict(telefono="movil"), 25),
        (dict(telefono="otro"), 15),
        (dict(tiene_email=True), 10),
        (dict(), 0),
        (dict(telefono="otro", tiene_instagram=True), 20),
        (dict(telefono="movil", tiene_instagram=True), 25),  # capped
    ],
)
def test_el_contacto_premia_el_celular_seguro(kwargs, puntos):
    base = calcular_puntaje(diagnostico=Diagnostico.WEB_OK, vitalidad=Vitalidad.SIN_SENIAL)
    assert (
        calcular_puntaje(diagnostico=Diagnostico.WEB_OK, vitalidad=Vitalidad.SIN_SENIAL, **kwargs)
        - base
        == puntos
    )


@pytest.mark.parametrize(
    "vitalidad, puntos",
    [
        (Vitalidad.GOOGLE_ACTIVO, 25),
        (Vitalidad.WHATSAPP_PUBLICADO, 20),
        (Vitalidad.WEB_RESPONDE, 15),
        (Vitalidad.GOOGLE_ABIERTO, 10),
        (Vitalidad.SIN_SENIAL, 5),
        (Vitalidad.DESCONOCIDA, 5),
    ],
)
def test_la_vitalidad_suma_segun_la_escala(vitalidad, puntos):
    assert calcular_puntaje(diagnostico=Diagnostico.WEB_OK, vitalidad=vitalidad) == puntos


@pytest.mark.parametrize(
    "resenas, puntos",
    [
        (None, 0),
        (0, 0),
        (1, 5),
        (4, 5),
        (5, 10),
        (15, 15),
        (49, 15),
        (50, 20),
        (900, 20),
    ],
)
def test_las_resenas_miden_la_clientela(resenas, puntos):
    base = calcular_puntaje(diagnostico=Diagnostico.WEB_OK, vitalidad=Vitalidad.SIN_SENIAL)
    assert (
        calcular_puntaje(
            diagnostico=Diagnostico.WEB_OK, vitalidad=Vitalidad.SIN_SENIAL, cantidad_resenas=resenas
        )
        - base
        == puntos
    )


def test_un_negocio_cerrado_nunca_pasa_el_tope():
    assert (
        calcular_puntaje(
            diagnostico=Diagnostico.SIN_WEB,
            telefono="movil",
            vitalidad=Vitalidad.GOOGLE_CERRADO,
            cantidad_resenas=500,
        )
        == TOPE_CERRADO
    )


@pytest.fixture
def base(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    return engine


# ------------------------------------------------------------- el orden real


def _lead_auditado(s, pid: str, prioridad: int, puntaje: int) -> int:
    contacto = Contacto(telefono_e164=f"+549221{pid:0>7}", es_movil=True, origen="test")
    s.add(contacto)
    s.flush()
    lead = Lead(
        fuente=Fuente.OVERTURE,
        place_id=pid,
        nombre=f"Negocio {pid}",
        rubro="almacen",
        ciudad="Baradero, Buenos Aires",
        estado=EstadoLead.AUDITADO,
        diagnostico=Diagnostico.SIN_WEB,
        prioridad=prioridad,
        puntaje_ficha=puntaje,
        contacto=contacto,
    )
    s.add(lead)
    s.flush()
    return lead.id


def test_el_explorador_del_panel_usa_los_dos_ejes(base, tmp_path, monkeypatch):
    """`ORDENES["mejores"]`: manda el diagnóstico, desempata la ficha.

    El lead de prioridad peor pero puntaje altísimo NO se adelanta: si se colara
    primero, el puntaje estaría pisando al diagnóstico y el orden dejaría de ser
    explicable.
    """
    from fastapi.testclient import TestClient

    from leadhunter import objetivos as objetivos_mod
    from leadhunter.objetivos import Objetivo
    from leadhunter.web import crear_app

    monkeypatch.setattr(objetivos_mod, "ARCHIVO", tmp_path / "objetivos.json")
    objetivos_mod.guardar([Objetivo(ciudad="Baradero, Buenos Aires")])

    with db.sesion() as s:
        peor = _lead_auditado(s, "peor", prioridad=10, puntaje=20)
        mejor = _lead_auditado(s, "mejor", prioridad=10, puntaje=80)
        otro_diag = _lead_auditado(s, "otro_diag", prioridad=20, puntaje=99)

    with TestClient(crear_app()) as cliente:
        items = cliente.get("/api/leads", params={"orden": "mejores"}).json()["items"]

    assert [i["id"] for i in items] == [mejor, peor, otro_diag]


# ------------------------------------------ saved at creation, redone at audit


class _ProveedorFalso:
    nombre = "google"

    def __init__(self, negocios):
        self._negocios = negocios

    async def buscar(self, rubro, zona):
        return self._negocios

    async def cerrar(self):
        pass


@pytest.mark.asyncio
async def test_la_prospeccion_guarda_el_puntaje_con_lo_que_trae_la_ficha(base, monkeypatch):
    """Saved when the lead is created, so the panel can filter and order by it."""
    from leadhunter.prospeccion import motor
    from leadhunter.prospeccion.base import Zona

    async def _sin_geocoding(ciudad, pais="AR"):
        return Zona(ciudad, -34.95, -58.0, -34.88, -57.91)

    monkeypatch.setattr(motor, "geocodificar", _sin_geocoding)

    proveedor = _ProveedorFalso(
        [
            NegocioCrudo(
                place_id="p-activo",
                nombre="Panadería La Esquina",
                categoria="bakery",
                telefono="+54 3329 41-2345",
                vitalidad=Vitalidad.GOOGLE_ACTIVO,
                redes={"instagram": "https://instagram.com/laesquina"},
                ficha={"cantidad_resenas": 20},
            ),
            NegocioCrudo(
                place_id="p-web",
                nombre="Estudio Contable",
                categoria="accounting",
                sitio_web="https://estudio.com.ar",
                vitalidad=Vitalidad.GOOGLE_ABIERTO,
            ),
        ]
    )

    await motor.barrer_zona("Baradero, Buenos Aires", proveedor=proveedor)

    with db.sesion() as s:
        leads = {l.place_id: l for l in s.scalars(select(Lead))}

    # 30 (no website) + 15 + 5 (phone, Instagram) + 25 (active) + 15 (20 reviews)
    assert leads["p-activo"].puntaje_ficha == 90
    assert leads["p-activo"].tiene_instagram is True
    # 10 (has a website, not audited) + 0 + 10 (open) + 0
    assert leads["p-web"].puntaje_ficha == 20


@pytest.mark.asyncio
async def test_la_auditoria_recalcula_el_puntaje(base, monkeypatch):
    """The audit learns the diagnosis and whether the phone is a mobile."""
    with db.sesion() as s:
        lead = Lead(
            fuente=Fuente.GOOGLE,
            place_id="p",
            nombre="Almacén",
            rubro="almacen",
            ciudad="Baradero, Buenos Aires",
            estado=EstadoLead.NUEVO,
            telefono_original="+54 9 3329 41-2345",
            vitalidad=Vitalidad.GOOGLE_ABIERTO,
            cantidad_resenas=3,
            puntaje_ficha=0,
        )
        s.add(lead)
        s.flush()
        lead_id = lead.id

    class _Auditor:
        def __init__(self, *a, **kw):
            pass

        async def auditar(self, web, tel, redes, pais=None):
            return ResultadoAuditoria(
                diagnostico=Diagnostico.SIN_WEB,
                detalle={"tiene_web": False},
                telefono_e164="+5493329412345",
                telefono_es_movil=True,
                origen_telefono="proveedor",
            )

        async def cerrar(self):
            pass

    monkeypatch.setattr(auditoria_proceso, "Auditor", _Auditor)
    await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        # 30 (SIN_WEB) + 25 (mobile) + 10 (open) + 5 (3 reviews)
        assert s.get(Lead, lead_id).puntaje_ficha == 70


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "antes, de_google, queda",
    [
        # The last review got old: no longer active.
        (Vitalidad.GOOGLE_ACTIVO, Vitalidad.GOOGLE_ABIERTO, Vitalidad.GOOGLE_ABIERTO),
        # A website that answered proves more than Google's bare "open".
        (Vitalidad.WEB_RESPONDE, Vitalidad.GOOGLE_ABIERTO, Vitalidad.WEB_RESPONDE),
        # A new review beats the website.
        (Vitalidad.WEB_RESPONDE, Vitalidad.GOOGLE_ACTIVO, Vitalidad.GOOGLE_ACTIVO),
        # Closed wins over anything.
        (Vitalidad.WHATSAPP_PUBLICADO, Vitalidad.GOOGLE_CERRADO, Vitalidad.GOOGLE_CERRADO),
    ],
)
async def test_un_nuevo_barrido_renueva_la_vitalidad_y_el_puntaje(
    base, monkeypatch, antes, de_google, queda
):
    from leadhunter.prospeccion import motor
    from leadhunter.prospeccion.base import Zona

    async def _sin_geocoding(ciudad, pais="AR"):
        return Zona(ciudad, -34.95, -58.0, -34.88, -57.91)

    monkeypatch.setattr(motor, "geocodificar", _sin_geocoding)
    with db.sesion() as s:
        s.add(
            Lead(
                fuente=Fuente.GOOGLE,
                place_id="p",
                nombre="Almacén",
                rubro="almacen",
                ciudad="Baradero, Buenos Aires",
                estado=EstadoLead.AUDITADO,
                diagnostico=Diagnostico.SIN_WEB,
                vitalidad=antes,
                puntaje_ficha=0,
            )
        )

    await motor.barrer_zona(
        "Baradero, Buenos Aires",
        proveedor=_ProveedorFalso(
            [
                NegocioCrudo(
                    place_id="p",
                    nombre="Almacén",
                    vitalidad=de_google,
                    ficha={"cantidad_resenas": 0},
                ),
            ]
        ),
    )

    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.vitalidad is queda
        assert lead.puntaje_ficha == calcular_puntaje(
            diagnostico=Diagnostico.SIN_WEB, vitalidad=queda, cantidad_resenas=0
        )
