"""La auditoría ya no archiva leads por motivos de envío.

LeadHunter arma una base de prospectos, no manda mensajes. Por eso un número
compartido, una cadena o la falta de teléfono/email cuando hay un perfil
verificable no son motivos para mandar el lead a `vistos` (que borra nombre,
teléfono, dirección y URL). El único descarte que queda es el lead sin ninguna
forma de contacto ni perfil.
"""

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter.auditoria import proceso as auditoria_proceso
from leadhunter.auditoria.auditor import ResultadoAuditoria
from leadhunter.models import (
    Base,
    Contacto,
    Diagnostico,
    EstadoLead,
    Fuente,
    Lead,
    MotivoDescarte,
    Visto,
)

TELEFONO = "+5492211234567"


@pytest.fixture
def base(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    return engine


def _lead(place_id: str, nombre: str = "Gimnasio Olimpo", **kw) -> int:
    with db.sesion() as s:
        lead = Lead(
            fuente=Fuente.OVERTURE,
            place_id=place_id,
            nombre=nombre,
            rubro="gimnasio",
            ciudad="La Plata",
            estado=EstadoLead.NUEVO,
            **kw,
        )
        s.add(lead)
        s.flush()
        return lead.id


def _mockear_auditor(monkeypatch, *, diagnostico, telefono=None, redes=None):
    class _Auditor:
        def __init__(self, *a, **kw):
            pass

        async def auditar(self, web, tel, redes_in, pais=None):
            return ResultadoAuditoria(
                diagnostico=diagnostico,
                detalle={},
                redes=redes or {},
                telefono_e164=telefono,
                telefono_es_movil=bool(telefono),
                origen_telefono="proveedor" if telefono else "ninguno",
            )

        async def cerrar(self):
            pass

    monkeypatch.setattr(auditoria_proceso, "Auditor", _Auditor)


def _vistos() -> list[Visto]:
    with db.sesion() as s:
        return list(s.scalars(select(Visto)))


@pytest.mark.asyncio
async def test_dos_leads_con_el_mismo_telefono_quedan_los_dos(base, monkeypatch):
    a = _lead("p-a", nombre="Olimpo Centro")
    b = _lead("p-b", nombre="Gimnasio Atlas")
    _mockear_auditor(monkeypatch, diagnostico=Diagnostico.SIN_WEB, telefono=TELEFONO)

    await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        leads = [s.get(Lead, a), s.get(Lead, b)]
        assert all(l is not None for l in leads), "uno se archivó por número ya usado"
        assert {l.estado for l in leads} == {EstadoLead.AUDITADO}
        assert leads[0].contacto_id == leads[1].contacto_id, "comparten el mismo Contacto"
        assert s.query(Contacto).count() == 1
    assert _vistos() == []


@pytest.mark.asyncio
async def test_una_cadena_queda_en_leads_marcada(base, monkeypatch):
    # Una franquicia conocida se detecta con una sola sucursal.
    lead_id = _lead("p-cadena", nombre="Grido Helado")
    _mockear_auditor(monkeypatch, diagnostico=Diagnostico.SIN_WEB, telefono=TELEFONO)

    resumen = await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        lead = s.get(Lead, lead_id)
        assert lead is not None, "la cadena se archivó"
        assert lead.es_cadena is True
        assert lead.estado is EstadoLead.AUDITADO
        assert lead.nombre == "Grido Helado"
    assert _vistos() == []
    assert resumen.cadenas == 1
    assert resumen.vendibles == 1, "una cadena sigue siendo un lead de la base"


@pytest.mark.asyncio
async def test_perfil_verificable_sin_telefono_ni_email_queda_auditado(base, monkeypatch):
    lead_id = _lead("p-insta")
    _mockear_auditor(
        monkeypatch,
        diagnostico=Diagnostico.SOLO_REDES,
        redes={"instagram": "https://instagram.com/olimpo.gym"},
    )

    resumen = await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        lead = s.get(Lead, lead_id)
        assert lead is not None, "se archivó un lead con perfil verificable"
        assert lead.estado is EstadoLead.AUDITADO
        assert lead.detalle_diagnostico["redes_verificadas"] == {
            "instagram": "https://instagram.com/olimpo.gym"
        }
    assert _vistos() == []
    assert resumen.sin_contacto == 0


@pytest.mark.asyncio
async def test_sin_telefono_email_ni_perfil_se_sigue_archivando(base, monkeypatch):
    """Comportamiento previo que se mantiene: no hay nada para guardar."""
    lead_id = _lead("p-nada")
    # Un Facebook numérico no es un perfil verificable.
    _mockear_auditor(
        monkeypatch,
        diagnostico=Diagnostico.SIN_WEB,
        redes={"facebook": "https://facebook.com/100063512345678"},
    )

    resumen = await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        assert s.get(Lead, lead_id) is None
    vistos = _vistos()
    assert [v.motivo for v in vistos] == [MotivoDescarte.SIN_CONTACTO]
    assert resumen.sin_contacto == 1
