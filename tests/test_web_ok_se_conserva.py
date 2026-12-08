"""Un negocio con web sana no es un lead de hoy, pero tampoco es basura.

Hasta ahora la auditoría mandaba los `WEB_OK` a `vistos`, que guarda seis campos
(fuente, place_id, motivo, rubro, ciudad, fecha) y borra nombre, teléfono,
dirección, sitio web y el detalle del diagnóstico. Para siempre.

Eso destruía dos cosas:

1. El mercado del producto de remodelación de web vieja: son exactamente esos
   negocios.
2. El único segmento del embudo con **prueba positiva de que el negocio
   existe** — el servidor contestó, alguien paga el hosting. Los diagnósticos
   que el sistema prioriza (`SOLO_REDES`, `SIN_WEB`) no prueban nada de eso.

Recuperarlos después cuesta volver a barrer la ciudad entera. Guardarlos cuesta
unos KB. Estos tests fijan que se conserven enteros y que, al mismo tiempo, no
se cuelen en ninguna etapa aguas abajo ni ocupen un lugar en el dedupe de
teléfonos.
"""

from datetime import timedelta

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter.auditoria import proceso as auditoria_proceso
from leadhunter.auditoria.auditor import ResultadoAuditoria
from leadhunter.models import (
    ESTADOS_TERMINALES,
    Base,
    Contacto,
    ContactoEmail,
    Diagnostico,
    EstadoLead,
    Fuente,
    Lead,
    Visto,
    ahora,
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


def _lead_con_web(email: str | None = "dueño@olimpo.com.ar") -> int:
    """Un negocio recién prospectado, con todos los datos que hay que conservar."""
    with db.sesion() as s:
        lead = Lead(
            fuente=Fuente.OVERTURE,
            place_id="p-web-ok",
            nombre="Gimnasio Olimpo",
            direccion="Calle 7 1234, La Plata",
            telefono_original="0221 15-4123456",
            sitio_web="https://olimpo.com.ar",
            rubro="gimnasio",
            ciudad="La Plata",
            estado=EstadoLead.NUEVO,
            detalle_diagnostico={"email": email} if email else {},
        )
        s.add(lead)
        s.flush()
        return lead.id


def _mockear_auditoria_web_ok(monkeypatch, telefono: str | None = TELEFONO):
    """La auditoría real pega al sitio; acá se le fija el veredicto WEB_OK.

    Devuelve teléfono a propósito: la prueba interesante es que, aun teniendo
    número, el lead no se lleva un `Contacto`.
    """

    class _Auditor:
        def __init__(self, *a, **kw):
            pass

        async def auditar(self, web, tel, redes):
            return ResultadoAuditoria(
                diagnostico=Diagnostico.WEB_OK,
                detalle={"https": True, "segundos_carga": 1.2},
                redes={"instagram": "olimpo"},
                telefono_e164=telefono,
                telefono_es_movil=bool(telefono),
                origen_telefono="proveedor" if telefono else "ninguno",
            )

        async def cerrar(self):
            pass

    monkeypatch.setattr(auditoria_proceso, "Auditor", _Auditor)


@pytest.mark.asyncio
async def test_un_web_ok_conserva_sus_datos_y_no_se_archiva(base, monkeypatch):
    lead_id = _lead_con_web()
    _mockear_auditoria_web_ok(monkeypatch)

    resumen = await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        lead = s.get(Lead, lead_id)
        assert lead is not None, "se archivó y se perdió el negocio entero"
        assert lead.estado is EstadoLead.NO_VENDIBLE
        # Lo que `vistos` borraba y ahora sobrevive.
        assert lead.nombre == "Gimnasio Olimpo"
        assert lead.telefono_original == "0221 15-4123456"
        assert lead.direccion == "Calle 7 1234, La Plata"
        assert lead.sitio_web == "https://olimpo.com.ar"
        # Y el diagnóstico completo, que es lo que va a leer el producto de
        # remodelación para decidir si la web es vieja.
        assert lead.diagnostico is Diagnostico.WEB_OK
        assert lead.detalle_diagnostico["segundos_carga"] == 1.2
        assert lead.detalle_diagnostico["redes"] == {"instagram": "olimpo"}

    assert resumen.web_ok_conservados == 1
    assert "conservados" in str(resumen)


@pytest.mark.asyncio
async def test_un_web_ok_no_deja_fila_en_vistos(base, monkeypatch):
    """`vistos` es la tabla que borra los datos: el WEB_OK no tiene que pasar por ahí."""
    _lead_con_web()
    _mockear_auditoria_web_ok(monkeypatch)

    await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        assert s.scalar(select(Visto)) is None


@pytest.mark.asyncio
async def test_un_web_ok_no_ocupa_un_lugar_en_el_dedupe_de_telefonos(base, monkeypatch):
    """Tiene número, pero no le corresponde un `Contacto`.

    `Contacto` es el registro de "a este número ya lo usamos". Un negocio al que
    nunca le vamos a escribir no puede quemar el teléfono de otro local que
    comparta la línea, ni aparecer como destinatario posible en ninguna etapa.
    """
    _lead_con_web()
    _mockear_auditoria_web_ok(monkeypatch)

    await auditoria_proceso.auditar_pendientes(limite=10)

    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.contacto is None
        assert lead.contacto_email is None
        assert s.scalar(select(func.count(Contacto.id))) == 0
        # Tampoco email: queda en `detalle_diagnostico`, no en `contactos_email`.
        assert s.scalar(select(func.count(ContactoEmail.id))) == 0


@pytest.mark.asyncio
async def test_un_no_vendible_no_queda_en_la_cola_del_bucle(base, monkeypatch):
    """Si siguiera contando como cola, el bucle giraría sin bajar el contador."""
    from leadhunter.orquestador import cola_pendiente

    _lead_con_web()
    _mockear_auditoria_web_ok(monkeypatch)
    await auditoria_proceso.auditar_pendientes(limite=10)

    assert cola_pendiente() == 0
    with db.sesion() as s:
        assert s.scalar(select(Lead)).estado is EstadoLead.NO_VENDIBLE


def test_compactar_descartados_no_vacia_un_no_vendible(base):
    """Compactar borra nombre, dirección, teléfono y URL: justo lo que dejamos de tirar."""
    from leadhunter.retencion import compactar_descartados

    with db.sesion() as s:
        s.add(
            Lead(
                fuente=Fuente.OVERTURE,
                place_id="p-viejo",
                nombre="Gimnasio Olimpo",
                direccion="Calle 7 1234, La Plata",
                telefono_original="0221 15-4123456",
                sitio_web="https://olimpo.com.ar",
                rubro="gimnasio",
                ciudad="La Plata",
                estado=EstadoLead.NO_VENDIBLE,
                diagnostico=Diagnostico.WEB_OK,
                detalle_diagnostico={"https": True},
                # Bien pasado el período de gracia: si lo fuera a agarrar, lo agarra.
                actualizado_en=ahora() - timedelta(days=365),
            )
        )

    assert compactar_descartados(dias_gracia=7) == 0

    with db.sesion() as s:
        lead = s.scalar(select(Lead))
        assert lead.nombre == "Gimnasio Olimpo"
        assert lead.direccion == "Calle 7 1234, La Plata"
        assert lead.telefono_original == "0221 15-4123456"
        assert lead.sitio_web == "https://olimpo.com.ar"
        assert lead.detalle_diagnostico == {"https": True}


def test_no_vendible_es_terminal():
    """Sin esto, alguna etapa futura podría volver a moverlo y perderlo de vista."""
    assert EstadoLead.NO_VENDIBLE in ESTADOS_TERMINALES
