"""Tests del modelo de datos. Corren contra SQLite en memoria: rápidos y sin red."""

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from leadhunter import db
from leadhunter.models import (
    Base,
    Contacto,
    Diagnostico,
    EstadoLead,
    Fuente,
    Lead,
    UsoApi,
)


@pytest.fixture
def s(monkeypatch) -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    Sesion = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", Sesion)
    with Sesion() as sesion:
        yield sesion


def _lead(**kw) -> Lead:
    base = dict(
        fuente=Fuente.OVERPASS,
        place_id="node/123",
        nombre="Gimnasio Olimpo",
        rubro="gimnasio",
        ciudad="La Plata",
    )
    return Lead(**{**base, **kw})


# --- Anti-duplicados -------------------------------------------------------


def test_mismo_place_id_no_se_puede_insertar_dos_veces(s: Session):
    s.add(_lead())
    s.commit()

    # Mismo negocio, nombre distinto: el nombre no debe engañar al dedupe.
    s.add(_lead(nombre="Gym Olimpo Fitness Center"))
    with pytest.raises(IntegrityError):
        s.commit()


def test_mismo_place_id_en_fuentes_distintas_si_convive(s: Session):
    """Un negocio puede estar en OSM y en Google con IDs que casualmente coincidan."""
    s.add(_lead(fuente=Fuente.OVERPASS, place_id="123"))
    s.add(_lead(fuente=Fuente.GOOGLE, place_id="123"))
    s.commit()
    assert s.scalar(select(Lead).where(Lead.fuente == Fuente.GOOGLE)) is not None


def test_lead_existe(s: Session):
    s.add(_lead(place_id="node/999"))
    s.commit()
    assert db.lead_existe(s, Fuente.OVERPASS, "node/999")
    assert not db.lead_existe(s, Fuente.OVERPASS, "node/000")


# --- Dedupe por teléfono (el caso de la cadena con sucursales) -------------


def test_cinco_sucursales_comparten_un_solo_contacto(s: Session):
    tel = "+5491123456789"
    for i in range(5):
        c = db.obtener_o_crear_contacto(s, tel, es_movil=True, origen="google")
        s.add(_lead(place_id=f"sucursal-{i}", contacto=c))
    s.commit()

    assert s.query(Contacto).count() == 1, "el mismo número no puede duplicarse"
    assert s.query(Lead).count() == 5
    assert len(s.scalar(select(Contacto)).leads) == 5


def test_los_estados_de_mensajeria_ya_no_existen():
    """La base arma prospectos: no hay redacción, revisión ni contacto."""
    nombres = {e.name for e in EstadoLead}
    assert nombres == {"NUEVO", "AUDITADO", "ERROR_AUDITORIA", "SIN_CONTACTO", "NO_VENDIBLE"}
    for columna in ("mensaje_propuesto", "cierre", "cuerpo_email", "respondio_en", "google_estado"):
        assert not hasattr(Lead, columna), columna
    assert not hasattr(Contacto, "contactado_en")
    assert not hasattr(Contacto, "tiene_whatsapp")


def test_link_whatsapp_saca_el_mas(s: Session):
    c = db.obtener_o_crear_contacto(s, "+5491123456789", True, "google")
    assert c.link_whatsapp_base == "https://wa.me/5491123456789"


# --- Estado y diagnóstico son independientes ------------------------------


def test_se_conserva_el_diagnostico_despues_de_auditar(s: Session):
    """El motivo por el que armamos este modelo: no perder el hallazgo al avanzar."""
    lead = _lead(diagnostico=Diagnostico.SOLO_REDES)
    lead.contacto = db.obtener_o_crear_contacto(s, "+5491100000000", True, "google")
    s.add(lead)
    s.commit()

    lead.estado = EstadoLead.AUDITADO
    s.commit()

    assert lead.estado is EstadoLead.AUDITADO
    assert lead.diagnostico is Diagnostico.SOLO_REDES


def test_detalle_diagnostico_guarda_json(s: Session):
    lead = _lead(
        diagnostico=Diagnostico.WEB_DEFICIENTE,
        detalle_diagnostico={"sin_viewport": True, "segundos_carga": 12.4, "https": False},
    )
    s.add(lead)
    s.commit()
    s.expunge_all()

    recuperado = s.scalar(select(Lead))
    assert recuperado.detalle_diagnostico["segundos_carga"] == 12.4
    assert recuperado.detalle_diagnostico["sin_viewport"] is True


def test_estado_por_defecto_es_nuevo(s: Session):
    lead = _lead()
    s.add(lead)
    s.commit()
    assert lead.estado is EstadoLead.NUEVO
    assert lead.diagnostico is None


# --- Retención de datos de Google (ToS: 30 días) --------------------------


def test_datos_de_overpass_nunca_vencen(s: Session):
    """OSM es ODbL, se puede guardar para siempre. Sólo caduca lo de Google."""
    from datetime import UTC, datetime, timedelta

    lead = _lead(
        fuente=Fuente.OVERPASS,
        datos_refrescados_en=datetime.now(UTC) - timedelta(days=400),
    )
    assert not lead.datos_vencidos


def test_datos_de_google_vencen_a_los_30_dias(s: Session):
    from datetime import UTC, datetime, timedelta

    reciente = _lead(
        fuente=Fuente.GOOGLE, datos_refrescados_en=datetime.now(UTC) - timedelta(days=29)
    )
    viejo = _lead(fuente=Fuente.GOOGLE, datos_refrescados_en=datetime.now(UTC) - timedelta(days=31))
    assert not reciente.datos_vencidos
    assert viejo.datos_vencidos


# --- Cuota de API ---------------------------------------------------------


def test_cuota_acumula_por_dia_y_proveedor(s: Session):
    assert db.consumo_hoy(s, "google") == 0
    db.registrar_uso(s, "google", 5)
    db.registrar_uso(s, "google", 3)
    db.registrar_uso(s, "overpass", 10)
    s.commit()

    assert db.consumo_hoy(s, "google") == 8
    assert db.consumo_hoy(s, "overpass") == 10
    assert s.query(UsoApi).count() == 2
