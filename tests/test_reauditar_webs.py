"""Re-audit the websites of leads already saved, after the criteria change."""

import httpx
import pytest
import respx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter.models import (
    Base,
    Contacto,
    Diagnostico,
    EstadoLead,
    Fuente,
    Lead,
)

PAGINA_SANA = (
    "<html><head><title>Ferretería</title>"
    '<meta name="viewport" content="width=device-width"></head><body>'
    + "<p>Ferretería con todo para la casa, herramientas y bulonería.</p>" * 10
    + "</body></html>"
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


def _guardado(sitio: str, diagnostico: Diagnostico, estado: EstadoLead, detalle: dict) -> int:
    with db.sesion() as s:
        lead = Lead(
            fuente=Fuente.GOOGLE,
            place_id=f"p-{sitio}",
            nombre="Remis del Centro",
            telefono_original="011 15-3456-7890",
            sitio_web=sitio,
            rubro="taxi",
            ciudad="San Pedro",
            estado=estado,
            diagnostico=diagnostico,
            intentos_auditoria=1,
            detalle_diagnostico=detalle,
        )
        s.add(lead)
        s.flush()
        return lead.id


def _ficha_de_gurugo() -> int:
    """Saved as a sound website; it is a directory listing."""
    return _guardado(
        "https://www.gurugo.com.ar/fichas/remis",
        Diagnostico.WEB_OK,
        EstadoLead.NO_VENDIBLE,
        {
            "tiene_web": True,
            "responde": True,
            "email": "remis@gmail.com",  # the provider's: must survive
            # Scraped from the directory page: Gurugo's, not the business's.
            "redes": {"facebook": "https://facebook.com/directorio.ejemplo"},
            "redes_en_web": ["facebook"],
            "sin_viewport": False,
        },
    )


async def test_la_simulacion_cuenta_pero_no_toca_nada(base):
    from leadhunter.reparar import reauditar_webs

    lead_id = _ficha_de_gurugo()
    resumen = await reauditar_webs(dry_run=True)

    assert resumen.a_revisar == 1
    with db.sesion() as s:
        lead = s.get(Lead, lead_id)
        assert lead.diagnostico is Diagnostico.WEB_OK
        assert lead.estado is EstadoLead.NO_VENDIBLE
        assert lead.detalle_diagnostico["redes"]


async def test_aplicar_vuelve_a_auditar_con_el_criterio_nuevo(base):
    from leadhunter.reparar import reauditar_webs

    lead_id = _ficha_de_gurugo()
    resumen = await reauditar_webs(dry_run=False)

    assert resumen.a_revisar == 1
    assert resumen.cambios == {"WEB_OK -> SIN_WEB": 1}
    with db.sesion() as s:
        lead = s.get(Lead, lead_id)
        assert lead.diagnostico is Diagnostico.SIN_WEB
        # Now a lead: it enters the pipeline with its phone like any new one.
        assert lead.estado is EstadoLead.AUDITADO
        assert lead.contacto is not None
        assert lead.contacto_email.email == "remis@gmail.com"
        detalle = lead.detalle_diagnostico
        assert detalle["plataforma_ajena"] is True
        # Nothing of the old audit is left behind.
        assert "responde" not in detalle
        assert "sin_viewport" not in detalle
        assert detalle["redes"] == {}


@respx.mock
async def test_una_web_que_sigue_igual_queda_igual(base):
    from leadhunter.reparar import reauditar_webs

    respx.get("https://ferreteria.com.ar").mock(return_value=httpx.Response(200, html=PAGINA_SANA))
    lead_id = _guardado(
        "https://ferreteria.com.ar",
        Diagnostico.WEB_OK,
        EstadoLead.NO_VENDIBLE,
        {"tiene_web": True, "responde": True},
    )
    resumen = await reauditar_webs(dry_run=False)

    assert resumen.cambios == {}
    with db.sesion() as s:
        lead = s.get(Lead, lead_id)
        assert lead.diagnostico is Diagnostico.WEB_OK
        assert lead.estado is EstadoLead.NO_VENDIBLE
        assert s.scalars(select(Contacto)).first() is None


async def test_los_leads_sin_web_no_se_tocan(base):
    from leadhunter.reparar import reauditar_webs

    lead_id = _guardado(None, Diagnostico.SIN_WEB, EstadoLead.AUDITADO, {"tiene_web": False})
    resumen = await reauditar_webs(dry_run=False)

    assert resumen.a_revisar == 0
    with db.sesion() as s:
        assert s.get(Lead, lead_id).intentos_auditoria == 1
