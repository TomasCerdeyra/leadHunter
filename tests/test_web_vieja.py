"""El diagnóstico WEB_VIEJA: el segundo producto, sobre el único segmento vivo.

Hasta acá el diagnóstico era binario y todo lo que miraba era técnico: viewport,
HTTPS, certificado, velocidad, contenido, título. Una web hecha en 2011 que
técnicamente anda bien —certificado válido, carga en un segundo, tiene
viewport— salía `WEB_OK` y se daba por perdida, cuando es exactamente el cliente
del producto de remodelación.

Lo que fijan estos tests, en orden de importancia:

1. Que varias señales de antigüedad juntas den `WEB_VIEJA`, y que una sola no
   alcance. El umbral no está calibrado contra datos reales (ver
   `auditoria/antiguedad.py`), así que lo que se puede fijar hoy no es el número
   exacto sino la forma del criterio: acumulativo y con piso.
2. Que un problema técnico siga ganando. Un certificado vencido se le muestra al
   dueño en dos segundos; "está vieja" se discute.
3. Que quede el rastro de qué señales dispararon, que es lo único que va a
   permitir recalibrar sin volver a bajar el HTML de toda la base.
4. Que herede la vitalidad de una web que responde. Es la ventaja entera del
   segmento: el servidor contestó, alguien paga el hosting.
"""

from datetime import UTC, datetime

import httpx
import pytest
import respx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter.auditoria import proceso as auditoria_proceso
from leadhunter.auditoria.antiguedad import UMBRAL_WEB_VIEJA, es_web_vieja
from leadhunter.auditoria.auditor import Auditor, ResultadoAuditoria
from leadhunter.models import (
    DIAGNOSTICOS_VENDIBLES,
    PRIORIDAD_DIAGNOSTICO,
    Base,
    Diagnostico,
    EstadoLead,
    Fuente,
    Lead,
    Vitalidad,
)

ANIO_ACTUAL = datetime.now(UTC).year

RELLENO = (
    "Vendemos herramientas, tornillería, pinturas, electricidad y sanitarios "
    "para toda la zona. Atendemos de lunes a sábado de 8 a 13 y de 16 a 20 "
    "horas, y hacemos envíos a domicilio dentro de la ciudad. Trabajamos con "
    "las mejores marcas del mercado desde hace más de treinta años."
)

# Una web de 2009 que técnicamente no tiene nada roto: viewport, título,
# descripción, HTTPS y contenido de sobra. Antes de esta fase salía WEB_OK.
WEB_DE_2009 = f"""
<!DOCTYPE HTML PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN"
  "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html><head>
  <title>Ferretería El Tornillo</title>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="description" content="Ferretería en Baradero, herramientas y pinturas">
  <meta name="generator" content="Microsoft FrontPage 5.0">
  <script src="js/jquery-1.7.2.min.js"></script>
</head><body bgcolor="#FFFFFF">
  <table width="780" cellpadding="0" cellspacing="0" border="0">
    <tr><td><center><font size="4">Ferretería El Tornillo</font></center></td></tr>
    <tr><td>{RELLENO}</td></tr>
  </table>
  <p>&copy; 2009 Ferretería El Tornillo. Todos los derechos reservados.</p>
</body></html>
"""

# La misma ferretería, rehecha este año. Ninguna señal: doctype HTML5, sin
# tablas, jQuery al día, Open Graph puesto y el footer con el año corriente.
WEB_MODERNA = f"""
<!doctype html>
<html><head>
  <title>Ferretería El Tornillo</title>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="description" content="Ferretería en Baradero, herramientas y pinturas">
  <meta property="og:title" content="Ferretería El Tornillo">
  <meta property="og:image" content="https://tornillo.com.ar/tapa.jpg">
  <script src="/static/jquery-3.7.1.min.js"></script>
</head><body>
  <h1>Ferretería El Tornillo</h1>
  <p>{RELLENO}</p>
  <footer>© {ANIO_ACTUAL} Ferretería El Tornillo</footer>
</body></html>
"""


@pytest.fixture
async def auditor():
    a = Auditor(concurrencia=4, timeout=5)
    yield a
    await a.cerrar()


# --- El criterio ----------------------------------------------------------


@respx.mock
async def test_varias_senales_juntas_dan_web_vieja(auditor: Auditor):
    """Ninguna señal es concluyente sola; seis juntas no dejan mucha duda."""
    respx.get("https://tornillo.com.ar").mock(return_value=httpx.Response(200, html=WEB_DE_2009))
    r = await auditor.auditar("https://tornillo.com.ar", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.WEB_VIEJA


@respx.mock
async def test_una_web_moderna_sigue_siendo_web_ok(auditor: Auditor):
    respx.get("https://tornillo.com.ar").mock(return_value=httpx.Response(200, html=WEB_MODERNA))
    r = await auditor.auditar("https://tornillo.com.ar", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.WEB_OK
    assert r.detalle["senales_antiguedad"] == {}


@respx.mock
async def test_que_le_falte_open_graph_no_alcanza(auditor: Auditor):
    """La señal más débil de todas, y sola no puede mandar a nadie al segmento.

    Un sitio nuevo y austero puede perfectamente no tener Open Graph. Si esto
    alcanzara, el segmento de remodelación se llenaría de webs de este año.
    """
    respx.get("https://tornillo.com.ar").mock(
        return_value=httpx.Response(
            200,
            html=WEB_MODERNA.replace(
                '<meta property="og:title" content="Ferretería El Tornillo">', ""
            ).replace('<meta property="og:image" content="https://tornillo.com.ar/tapa.jpg">', ""),
        )
    )
    r = await auditor.auditar("https://tornillo.com.ar", "011 15-3456-7890")
    assert r.detalle["senales_antiguedad"] == {"sin_open_graph": 1}
    assert r.diagnostico is Diagnostico.WEB_OK


@respx.mock
async def test_dos_senales_flojas_tampoco_alcanzan(auditor: Auditor):
    """Hay un piso de puntaje además del mínimo de dos señales.

    Sin Open Graph y con el footer un par de años atrasado le pasa a media
    internet, incluidos sitios que se mantienen.
    """
    html = (
        WEB_MODERNA.replace('<meta property="og:title" content="Ferretería El Tornillo">', "")
        .replace('<meta property="og:image" content="https://tornillo.com.ar/tapa.jpg">', "")
        .replace(f"© {ANIO_ACTUAL}", f"© {ANIO_ACTUAL - 3}")
    )
    respx.get("https://tornillo.com.ar").mock(return_value=httpx.Response(200, html=html))
    r = await auditor.auditar("https://tornillo.com.ar", "011 15-3456-7890")
    assert set(r.detalle["senales_antiguedad"]) == {"sin_open_graph", "copyright_desactualizado"}
    assert r.detalle["puntaje_antiguedad"] < UMBRAL_WEB_VIEJA
    assert r.diagnostico is Diagnostico.WEB_OK


@respx.mock
async def test_un_problema_tecnico_le_gana_a_la_antiguedad(auditor: Auditor):
    """Los diagnósticos no se pisan: lo que se puede comprobar en el acto gana.

    Un sitio sin viewport es una web que no anda en el celular, y eso se le
    muestra al dueño en dos segundos con su propio teléfono. "Está vieja" es un
    argumento discutible, y no conviene cambiar uno por el otro.
    """
    respx.get("https://tornillo.com.ar").mock(
        return_value=httpx.Response(
            200,
            html=WEB_DE_2009.replace(
                '<meta name="viewport" content="width=device-width, initial-scale=1">', ""
            ),
        )
    )
    r = await auditor.auditar("https://tornillo.com.ar", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.WEB_DEFICIENTE
    assert r.detalle["sin_viewport"] is True
    # Pero la evidencia de antigüedad se guarda igual: el día que exista la
    # oferta de remodelación, éste también es cliente.
    assert r.detalle["senales_antiguedad"], "se midió y se tiró"


# --- El rastro para recalibrar -------------------------------------------


@respx.mock
async def test_el_detalle_guarda_que_senales_lo_dispararon(auditor: Auditor):
    """Sin esto, cambiar el umbral obliga a volver a bajar el HTML de toda la base."""
    respx.get("https://tornillo.com.ar").mock(return_value=httpx.Response(200, html=WEB_DE_2009))
    r = await auditor.auditar("https://tornillo.com.ar", "011 15-3456-7890")

    senales = r.detalle["senales_antiguedad"]
    assert set(senales) == {
        "doctype_viejo",
        "generador_discontinuado",
        "jquery_viejo",
        "tablas_de_maquetacion",
        "html_de_presentacion",
        "copyright_viejo",
        "sin_open_graph",
    }
    # El peso queda grabado junto al hallazgo, no sólo el nombre: cuando los
    # pesos se recalibren hay que poder comparar contra los de hoy.
    assert senales["generador_discontinuado"] == 3
    assert r.detalle["puntaje_antiguedad"] == sum(senales.values())
    # Y la evidencia cruda, que es lo que se le puede mostrar al dueño.
    assert r.detalle["anio_copyright"] == 2009
    assert r.detalle["jquery_version"] == "1.7"
    assert "FrontPage" in r.detalle["generador"]


def test_el_veredicto_se_puede_recalcular_desde_el_detalle_guardado():
    """`reparar.py` lo necesita: recalcular sin volver a parsear el HTML."""
    detalle = {"senales_antiguedad": {"flash": 3, "sin_open_graph": 1}, "puntaje_antiguedad": 4}
    assert es_web_vieja(detalle)
    assert not es_web_vieja({"senales_antiguedad": {}, "puntaje_antiguedad": 0})
    # Un detalle de antes de esta fase no tiene las claves y no rompe nada.
    assert not es_web_vieja({"tiene_web": True, "responde": True})


# --- Vitalidad ------------------------------------------------------------


@respx.mock
async def test_una_web_vieja_queda_con_vitalidad_de_web_que_responde(auditor: Auditor):
    """Es la ventaja entera del segmento sobre SIN_WEB y SOLO_REDES.

    Los dos diagnósticos que el sistema manda primero no prueban nada sobre si
    el negocio sigue abierto. Acá el servidor contestó: alguien paga el hosting.
    """
    respx.get("https://tornillo.com.ar").mock(return_value=httpx.Response(200, html=WEB_DE_2009))
    r = await auditor.auditar("https://tornillo.com.ar", "011 15-3456-7890")
    assert r.diagnostico is Diagnostico.WEB_VIEJA
    assert r.vitalidad is Vitalidad.WEB_RESPONDE


# --- Dónde queda en el embudo --------------------------------------------


def test_web_vieja_no_entra_a_la_cola_de_mensajes():
    """El prompt de hoy abre diciendo "vi que no tenés página".

    Decirle eso a alguien que sí tiene, y que además la está pagando, no es un
    mensaje flojo: es falso, y quema el contacto para el día que exista la
    oferta de remodelación. Entra cuando haya un prompt propio.
    """
    assert Diagnostico.WEB_VIEJA not in DIAGNOSTICOS_VENDIBLES


def test_esta_arriba_de_web_ok_y_abajo_de_todo_lo_vendible():
    """Es peor oportunidad que SIN_WEB para el producto de hoy —ya tiene web—
    pero es el único segmento con vida probada, y eso lo despega de WEB_OK."""
    prioridad = PRIORIDAD_DIAGNOSTICO[Diagnostico.WEB_VIEJA]
    assert prioridad > max(PRIORIDAD_DIAGNOSTICO[d] for d in DIAGNOSTICOS_VENDIBLES)
    assert prioridad < PRIORIDAD_DIAGNOSTICO[Diagnostico.WEB_OK]


def test_un_web_vieja_no_es_vendible_aunque_tenga_telefono():
    r = ResultadoAuditoria(
        diagnostico=Diagnostico.WEB_VIEJA,
        detalle={"tiene_web": True, "responde": True},
        telefono_e164="+5492211234567",
    )
    assert not r.es_vendible


# --- El paso por el pipeline ---------------------------------------------


@pytest.fixture
def base(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    return engine


async def test_un_web_vieja_se_conserva_entero_y_sin_mensaje(base, monkeypatch):
    """Mismo tratamiento que el WEB_OK: se guarda todo, no se le escribe nada."""

    class _Auditor:
        def __init__(self, *a, **kw):
            pass

        async def auditar(self, web, tel, redes, pais=None):
            return ResultadoAuditoria(
                diagnostico=Diagnostico.WEB_VIEJA,
                detalle={
                    "tiene_web": True,
                    "responde": True,
                    "senales_antiguedad": {"flash": 3, "copyright_viejo": 2},
                    "puntaje_antiguedad": 5,
                },
                telefono_e164="+5492211234567",
                telefono_es_movil=True,
                origen_telefono="proveedor",
            )

        async def cerrar(self):
            pass

    monkeypatch.setattr(auditoria_proceso, "Auditor", _Auditor)

    with db.sesion() as s:
        lead = Lead(
            fuente=Fuente.OVERTURE,
            place_id="p-vieja",
            nombre="Ferretería El Tornillo",
            telefono_original="03329 15-123456",
            sitio_web="https://tornillo.com.ar",
            rubro="ferreteria",
            ciudad="Baradero",
            estado=EstadoLead.NUEVO,
        )
        s.add(lead)
        s.flush()
        lead_id = lead.id

    resumen = await auditoria_proceso.auditar_pendientes(limite=10)

    assert resumen.web_viejas == 1
    assert resumen.vendibles == 0
    with db.sesion() as s:
        lead = s.get(Lead, lead_id)
        assert lead.estado is EstadoLead.NO_VENDIBLE, "no puede entrar a la cola de mensajes"
        assert lead.diagnostico is Diagnostico.WEB_VIEJA
        assert lead.vitalidad is Vitalidad.WEB_RESPONDE
        # No se le crea Contacto: no tiene que ocupar un lugar en el dedupe de
        # teléfonos de un producto que todavía no se le vende.
        assert lead.contacto is None
        # Y las señales quedan en la base, que es lo que hace consultable y
        # calibrable al segmento.
        assert lead.detalle_diagnostico["senales_antiguedad"] == {"flash": 3, "copyright_viejo": 2}


# --- Recalcular la base sin volver a barrer -------------------------------


def _web_ok_guardado(place_id: str = "p-guardado") -> int:
    """Un lead que la auditoría vieja dejó en NO_VENDIBLE por salir WEB_OK."""
    with db.sesion() as s:
        lead = Lead(
            fuente=Fuente.OVERTURE,
            place_id=place_id,
            nombre="Ferretería El Tornillo",
            telefono_original="03329 15-123456",
            sitio_web="https://tornillo.com.ar",
            rubro="ferreteria",
            ciudad="Baradero",
            estado=EstadoLead.NO_VENDIBLE,
            diagnostico=Diagnostico.WEB_OK,
            prioridad=PRIORIDAD_DIAGNOSTICO[Diagnostico.WEB_OK] * 10,
            detalle_diagnostico={"tiene_web": True, "responde": True},
        )
        s.add(lead)
        s.flush()
        return lead.id


@respx.mock
async def test_el_dry_run_informa_pero_no_toca_nada(base):
    """Es el default del comando: primero se ve cuántos son, después se aplica."""
    from leadhunter.reparar import rediagnosticar_web_vieja

    lead_id = _web_ok_guardado()
    respx.get("https://tornillo.com.ar").mock(return_value=httpx.Response(200, html=WEB_DE_2009))

    resumen = await rediagnosticar_web_vieja(dry_run=True)

    assert resumen.revisados == 1
    assert resumen.marcados_web_vieja == 1
    with db.sesion() as s:
        assert s.get(Lead, lead_id).diagnostico is Diagnostico.WEB_OK


@respx.mock
async def test_aplicar_reclasifica_sin_volver_a_barrer_la_ciudad(base):
    """La prospección es lo caro; esto sólo vuelve a bajar el HTML."""
    from leadhunter.reparar import rediagnosticar_web_vieja

    lead_id = _web_ok_guardado()
    respx.get("https://tornillo.com.ar").mock(return_value=httpx.Response(200, html=WEB_DE_2009))

    resumen = await rediagnosticar_web_vieja(dry_run=False)

    assert resumen.marcados_web_vieja == 1
    with db.sesion() as s:
        lead = s.get(Lead, lead_id)
        assert lead.diagnostico is Diagnostico.WEB_VIEJA
        # Baja de prioridad 99 a 4, y sigue sin poder recibir un mensaje.
        assert lead.prioridad == PRIORIDAD_DIAGNOSTICO[Diagnostico.WEB_VIEJA] * 10
        assert lead.estado is EstadoLead.NO_VENDIBLE
        assert lead.vitalidad is Vitalidad.WEB_RESPONDE
        assert lead.detalle_diagnostico["senales_antiguedad"]


@respx.mock
async def test_el_que_sigue_moderno_se_queda_como_esta(base):
    from leadhunter.reparar import rediagnosticar_web_vieja

    lead_id = _web_ok_guardado()
    respx.get("https://tornillo.com.ar").mock(return_value=httpx.Response(200, html=WEB_MODERNA))

    resumen = await rediagnosticar_web_vieja(dry_run=False)

    assert resumen.siguen_web_ok == 1
    assert resumen.marcados_web_vieja == 0
    with db.sesion() as s:
        assert s.get(Lead, lead_id).diagnostico is Diagnostico.WEB_OK


@respx.mock
async def test_un_sitio_que_hoy_se_cayo_no_se_toca(base):
    """Volverlo vendible es una re-auditoría completa, no un rediagnóstico.

    Habría que crearle `Contacto`, pasarlo por el dedupe de teléfonos y meterlo
    en la cola de mensajes. Este comando hace una sola cosa; se informa y se
    deja quieto.
    """
    from leadhunter.reparar import rediagnosticar_web_vieja

    lead_id = _web_ok_guardado()
    respx.get("https://tornillo.com.ar").mock(return_value=httpx.Response(503))

    resumen = await rediagnosticar_web_vieja(dry_run=False)

    assert resumen.cambiaron_a_otra_cosa == 1
    with db.sesion() as s:
        assert s.get(Lead, lead_id).diagnostico is Diagnostico.WEB_OK
