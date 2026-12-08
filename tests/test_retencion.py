"""Tests de la purga por retención.

Los ToS de Google Maps Platform sólo permiten cachear su contenido 30 días; el
place_id es la excepción explícita. Si la purga borrara el place_id, el
anti-duplicados se rompería y volveríamos a prospectar negocios ya guardados.
Si no purgara nada, incumpliríamos. Estos tests fijan las dos cosas.
"""

from datetime import timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from leadhunter import db
from leadhunter.models import Base, Diagnostico, EstadoLead, Fuente, Lead, ahora
from leadhunter.retencion import purgar_datos_vencidos


@pytest.fixture
def sesion_local(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    Sesion = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", Sesion)
    return Sesion


def _lead(fuente: Fuente, dias: int, **kw) -> Lead:
    base = dict(
        fuente=fuente,
        place_id=f"pid-{fuente}-{dias}",
        nombre="Gimnasio Olimpo",
        direccion="Calle 7 1234",
        telefono_original="0221 15-4123456",
        sitio_web="https://olimpo.com.ar",
        rubro="gimnasio",
        ciudad="La Plata",
        estado=EstadoLead.AUDITADO,
        diagnostico=Diagnostico.SIN_WEB,
        detalle_diagnostico={"tiene_web": False},
        prioridad=10,
        datos_refrescados_en=ahora() - timedelta(days=dias),
    )
    return Lead(**{**base, **kw})


def test_los_datos_de_google_vencidos_se_vacian(sesion_local):
    with db.sesion() as s:
        s.add(_lead(Fuente.GOOGLE, dias=45))

    assert purgar_datos_vencidos() == 1

    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.nombre is None
        assert lead.direccion is None
        assert lead.telefono_original is None
        assert lead.sitio_web is None


def test_el_place_id_sobrevive_a_la_purga(sesion_local):
    """Es la excepción explícita de los ToS y la clave del anti-duplicados."""
    with db.sesion() as s:
        s.add(_lead(Fuente.GOOGLE, dias=45))
    purgar_datos_vencidos()

    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.place_id == "pid-google-45"
        assert db.lead_existe(s, Fuente.GOOGLE, "pid-google-45"), (
            "sin place_id volveríamos a prospectar un negocio ya guardado"
        )


def test_nuestros_propios_datos_no_caducan(sesion_local):
    """Diagnóstico, prioridad y estado los generamos nosotros: no son de Google."""
    with db.sesion() as s:
        s.add(_lead(Fuente.GOOGLE, dias=45))
    purgar_datos_vencidos()

    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.diagnostico is Diagnostico.SIN_WEB
        assert lead.estado is EstadoLead.AUDITADO
        assert lead.prioridad == 10
        assert lead.detalle_diagnostico == {"tiene_web": False}


def test_los_datos_de_google_recientes_no_se_tocan(sesion_local):
    with db.sesion() as s:
        s.add(_lead(Fuente.GOOGLE, dias=10))
    assert purgar_datos_vencidos() == 0

    with db.sesion() as s:
        assert s.scalar(select(Lead)).nombre == "Gimnasio Olimpo"


def test_openstreetmap_nunca_se_purga(sesion_local):
    """OSM es ODbL: se puede guardar indefinidamente."""
    with db.sesion() as s:
        s.add(_lead(Fuente.OVERPASS, dias=900))
    assert purgar_datos_vencidos() == 0

    with db.sesion() as s:
        assert s.scalar(select(Lead)).nombre == "Gimnasio Olimpo"


def test_la_purga_es_idempotente(sesion_local):
    """Se corre a mano cuando se quiera: la segunda pasada no reprocesa lo ya vacío."""
    with db.sesion() as s:
        s.add(_lead(Fuente.GOOGLE, dias=45))
    assert purgar_datos_vencidos() == 1
    assert purgar_datos_vencidos() == 0


def test_se_purgan_tambien_los_leads_sin_auditar(sesion_local):
    """La retención no distingue por estado: 30 días es 30 días."""
    with db.sesion() as s:
        s.add(_lead(Fuente.GOOGLE, dias=45, estado=EstadoLead.NUEVO))
    assert purgar_datos_vencidos() == 1


# --- Compactación de descartados ------------------------------------------
#
# Un negocio con web sana no es un lead. La tentación es borrarlo, pero su
# place_id es lo único que evita redescubrirlo y reauditarlo en cada corrida,
# para siempre. Se conserva el esqueleto y se vacía el resto.


def _descartado(dias: int, estado=EstadoLead.SIN_CONTACTO) -> Lead:
    lead = _lead(Fuente.OVERTURE, dias=0, estado=estado)
    lead.place_id = f"pid-desc-{dias}-{estado}"
    lead.diagnostico = Diagnostico.WEB_OK
    lead.actualizado_en = ahora() - timedelta(days=dias)
    return lead


def test_los_descartados_viejos_se_vacian(sesion_local):
    from leadhunter.retencion import compactar_descartados

    with db.sesion() as s:
        s.add(_descartado(dias=30))

    assert compactar_descartados(dias_gracia=7) == 1

    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.nombre is None
        assert lead.sitio_web is None
        assert lead.detalle_diagnostico is None


def test_el_place_id_sobrevive_a_la_compactacion(sesion_local):
    """Sin esto, la próxima corrida lo redescubre y lo vuelve a auditar. Siempre."""
    from leadhunter.retencion import compactar_descartados

    with db.sesion() as s:
        s.add(_descartado(dias=30))
    compactar_descartados(dias_gracia=7)

    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.place_id == "pid-desc-30-SIN_CONTACTO"
        assert lead.estado is EstadoLead.SIN_CONTACTO
        assert lead.diagnostico is Diagnostico.WEB_OK
        assert lead.rubro == "gimnasio"
        assert db.lead_existe(s, Fuente.OVERTURE, lead.place_id)


def test_hay_dias_de_gracia_para_poder_revisar(sesion_local):
    from leadhunter.retencion import compactar_descartados

    with db.sesion() as s:
        s.add(_descartado(dias=2))
    assert compactar_descartados(dias_gracia=7) == 0

    with db.sesion() as s:
        assert s.scalar(select(Lead)).nombre == "Gimnasio Olimpo"


def test_los_leads_vivos_no_se_compactan(sesion_local):
    from leadhunter.retencion import compactar_descartados

    with db.sesion() as s:
        s.add(_descartado(dias=90, estado=EstadoLead.AUDITADO))
    assert compactar_descartados(dias_gracia=7) == 0


def test_los_no_vendibles_no_se_compactan(sesion_local):
    """Los WEB_OK se conservan enteros: son el mercado de remodelación."""
    from leadhunter.retencion import compactar_descartados

    with db.sesion() as s:
        s.add(_descartado(dias=90, estado=EstadoLead.NO_VENDIBLE))
    assert compactar_descartados(dias_gracia=7) == 0

    with db.sesion() as s:
        assert s.scalar(select(Lead)).nombre == "Gimnasio Olimpo"


def test_la_compactacion_es_idempotente(sesion_local):
    from leadhunter.retencion import compactar_descartados

    with db.sesion() as s:
        s.add(_descartado(dias=30))
    assert compactar_descartados(dias_gracia=7) == 1
    assert compactar_descartados(dias_gracia=7) == 0
