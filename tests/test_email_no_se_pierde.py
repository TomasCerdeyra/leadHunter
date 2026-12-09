"""El lead al que sólo se llega por email no se puede perder en ningún tramo.

Dos bugs reales de la misma familia, que se encontraron porque la base tenía 0
leads con email cuando el 63% de los negocios de Overture tiene uno:

1. La auditoría PISABA `detalle_diagnostico` entero, y ahí es donde la
   prospección deja el email. Se borraba antes de llegar a guardarlo.
2. El lead sin teléfono se archivaba en `vistos` ANTES de guardar el email, y
   `vistos` no guarda emails. El negocio al que sólo se puede llegar por mail
   se perdía para siempre.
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
    ContactoEmail,
    Diagnostico,
    EstadoLead,
    Fuente,
    Lead,
    Visto,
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


def _lead_prospectado(email="dueño@gmail.com"):
    """Un lead recién salido de la prospección: el email va en el detalle."""
    with db.sesion() as s:
        lead = Lead(
            fuente=Fuente.OVERTURE,
            place_id="p1",
            nombre="Gimnasio Sur",
            rubro="gimnasio",
            ciudad="La Plata",
            estado=EstadoLead.NUEVO,
            detalle_diagnostico={"email": email} if email else {},
        )
        s.add(lead)
        s.flush()
        return lead.id


def _mockear_auditoria(monkeypatch, telefono):
    """La auditoría real pega a sitios web; acá se le fija el resultado.

    Clave del test: `detalle` NO trae email — el auditor no lo conoce, sale del
    proveedor. Ese es justo el escenario donde el merge importa.
    """

    class _Auditor:
        def __init__(self, *a, **kw):
            pass

        async def auditar(self, web, tel, redes, pais=None):
            return ResultadoAuditoria(
                diagnostico=Diagnostico.SOLO_REDES,
                detalle={"nota": "solo instagram"},
                redes={"instagram": "x"},
                telefono_e164=telefono,
                telefono_es_movil=bool(telefono),
                origen_telefono="proveedor" if telefono else "ninguno",
            )

        async def cerrar(self):
            pass

    monkeypatch.setattr(auditoria_proceso, "Auditor", _Auditor)


@pytest.mark.asyncio
async def test_la_auditoria_no_pisa_el_email_del_proveedor(base, monkeypatch):
    lead_id = _lead_prospectado()
    _mockear_auditoria(monkeypatch, "+5492211234567")

    await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        lead = s.get(Lead, lead_id)
        assert lead.estado is EstadoLead.AUDITADO
        # El dato del auditor entró...
        assert lead.detalle_diagnostico["nota"] == "solo instagram"
        # ...y el del proveedor sobrevivió.
        assert lead.detalle_diagnostico["email"] == "dueño@gmail.com"
        assert lead.contacto_email is not None
        assert lead.contacto_email.email == "dueño@gmail.com"


@pytest.mark.asyncio
async def test_sin_telefono_pero_con_email_sigue_siendo_lead(base, monkeypatch):
    """Antes se archivaba y se perdía la dirección. Ahora queda para el mail."""
    lead_id = _lead_prospectado()
    _mockear_auditoria(monkeypatch, None)  # el auditor no encontró teléfono

    resumen = await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        lead = s.get(Lead, lead_id)
        assert lead is not None, "se archivó y se perdió el email"
        assert lead.estado is EstadoLead.AUDITADO
        assert lead.contacto is None  # no hay a quién mandarle WhatsApp
        assert lead.contacto_email.email == "dueño@gmail.com"
        assert s.scalar(select(Visto)) is None

    assert resumen.solo_email == 1
    assert resumen.sin_contacto == 0


@pytest.mark.asyncio
async def test_sin_telefono_y_sin_email_si_se_descarta(base, monkeypatch):
    """Sin ninguna forma de llegarle no es un lead: se archiva como siempre."""
    lead_id = _lead_prospectado(email=None)
    _mockear_auditoria(monkeypatch, None)

    resumen = await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        assert s.get(Lead, lead_id) is None
        assert s.scalar(select(Visto)) is not None
        assert s.scalar(select(ContactoEmail)) is None

    assert resumen.sin_contacto == 1
    assert resumen.solo_email == 0


@pytest.mark.asyncio
async def test_el_lead_solo_email_no_traba_el_bucle(base, monkeypatch):
    """Ya auditado, no puede seguir contando como cola: el agente giraría para
    siempre sin bajar nunca el contador."""
    from leadhunter.orquestador import cola_pendiente

    _lead_prospectado()
    _mockear_auditoria(monkeypatch, None)
    await auditoria_proceso.auditar_pendientes(limite=10)

    assert cola_pendiente() == 0


@pytest.mark.asyncio
async def test_el_lead_solo_email_queda_en_la_base_con_su_email(base, monkeypatch):
    from sqlalchemy import func

    _lead_prospectado()
    _mockear_auditoria(monkeypatch, None)
    await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.estado is EstadoLead.AUDITADO
        assert lead.contacto_id is None
        assert lead.contacto_email.email == "dueño@gmail.com"
        assert s.scalar(select(func.count(ContactoEmail.id))) == 1


def _mockear_auditoria_con_mail_web(monkeypatch, telefono, diagnostico=Diagnostico.WEB_DEFICIENTE):
    class _Auditor:
        def __init__(self, *a, **kw):
            pass

        async def auditar(self, web, tel, redes, pais=None):
            return ResultadoAuditoria(
                diagnostico=diagnostico,
                detalle={
                    "email_web": "ventas@gimnasiosur.com.ar",
                    "emails_en_web": ["ventas@gimnasiosur.com.ar"],
                },
                telefono_e164=telefono,
                telefono_es_movil=bool(telefono),
                origen_telefono="proveedor" if telefono else "ninguno",
            )

        async def cerrar(self):
            pass

    monkeypatch.setattr(auditoria_proceso, "Auditor", _Auditor)


@pytest.mark.asyncio
async def test_el_mail_encontrado_en_la_web_queda_como_contacto(base, monkeypatch):
    lead_id = _lead_prospectado(email=None)
    _mockear_auditoria_con_mail_web(monkeypatch, None)

    resumen = await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        lead = s.get(Lead, lead_id)
        assert lead.estado is EstadoLead.AUDITADO
        assert lead.contacto_email.email == "ventas@gimnasiosur.com.ar"
        assert lead.contacto_email.origen == "web"
    assert resumen.solo_email == 1


@pytest.mark.asyncio
async def test_el_mail_del_proveedor_gana_sobre_el_de_la_web(base, monkeypatch):
    lead_id = _lead_prospectado()
    _mockear_auditoria_con_mail_web(monkeypatch, "+5492211234567")

    await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        assert s.get(Lead, lead_id).contacto_email.email == "dueño@gmail.com"
