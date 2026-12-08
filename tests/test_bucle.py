"""Tests del bucle de trabajo continuo.

Lo que importa acá es que nada se cuelgue y que el bucle sólo audite: salir a
buscar negocios (gastar pedidos de Google) se larga a mano desde el panel. Todo con SQLite en memoria y las etapas mockeadas: sin red y sin
tocar Supabase.
"""

import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db, orquestador
from leadhunter import objetivos as objetivos_mod
from leadhunter.actividad import ACTIVIDAD
from leadhunter.models import Base, Contacto, EstadoLead, Fuente, Lead
from leadhunter.objetivos import Objetivo


@pytest.fixture
def base(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(objetivos_mod, "ARCHIVO", tmp_path / "objetivos.json")
    objetivos_mod.guardar([Objetivo(ciudad="La Plata")])
    ACTIVIDAD.terminar("")
    return engine


def _lead(s, estado, pid="p1", con_telefono=True):
    lead = Lead(
        fuente=Fuente.OVERTURE,
        place_id=pid,
        nombre="Full Gym",
        rubro="gimnasio",
        ciudad="La Plata",
        estado=estado,
    )
    if con_telefono:
        contacto = Contacto(telefono_e164=f"+5492211{pid:0>6}", es_movil=True, origen="test")
        s.add(contacto)
        s.flush()
        lead.contacto = contacto
    s.add(lead)
    return lead


class _Prospeccion:
    encontrados = 10
    nuevos = 4
    avance = None


def _mockear(monkeypatch, hechos):
    """Reemplaza las etapas por registradores, para ver cuál se eligió."""

    async def auditar(limite):
        hechos.append(("auditoria", limite))
        return "auditados 5"

    async def barrer(ciudad, *a, **kw):
        hechos.append(("prospeccion", ciudad))
        return _Prospeccion()

    monkeypatch.setattr(orquestador, "auditar_pendientes", auditar)
    # The loop must not prospect: any sweep, wherever it is called from, is
    # recorded so a test can prove it never happened.
    from leadhunter.prospeccion import barrido, motor

    monkeypatch.setattr(motor, "barrer_zona", barrer)
    monkeypatch.setattr(barrido, "barrer_ciudad", barrer)


# --------------------------------------------------------------- prioridades


def test_las_etapas_del_bucle():
    assert db.ETAPAS_DEL_BUCLE == ("prospeccion", "auditoria")


@pytest.mark.asyncio
async def test_auditar_va_antes_que_prospectar(base, monkeypatch):
    """No se traen leads nuevos si los que ya están no se miraron."""
    hechos = []
    _mockear(monkeypatch, hechos)
    with db.sesion() as s:
        _lead(s, EstadoLead.NUEVO, "p1")

    paso = await orquestador.un_paso()

    assert paso.que == "auditoria"
    assert hechos == [("auditoria", 40)]


@pytest.mark.asyncio
async def test_sin_cola_no_sale_a_prospectar(base, monkeypatch):
    """S12: the loop never spends Google requests on its own."""
    hechos = []
    _mockear(monkeypatch, hechos)
    antes = objetivos_mod.ARCHIVO.read_text(encoding="utf-8")

    paso = await orquestador.un_paso()

    assert paso.que == "sin_trabajo"
    assert not paso.hubo_trabajo
    assert hechos == []
    assert "panel" in paso.detalle
    # No city picked, no city added.
    assert objetivos_mod.ARCHIVO.read_text(encoding="utf-8") == antes
    assert not hasattr(objetivos_mod, "proximo")
    assert not hasattr(objetivos_mod, "expandir")


@pytest.mark.asyncio
async def test_con_cola_audita_y_no_prospecta(base, monkeypatch):
    hechos = []
    _mockear(monkeypatch, hechos)
    with db.sesion() as s:
        _lead(s, EstadoLead.NUEVO, "p1")

    for _ in range(3):
        await orquestador.un_paso()

    assert all(h[0] == "auditoria" for h in hechos)


@pytest.mark.asyncio
async def test_el_ciclo_completo_solo_audita(base, monkeypatch):
    hechos = []
    _mockear(monkeypatch, hechos)

    resultado = await orquestador.ciclo_completo(limite_auditoria=7)

    assert hechos == [("auditoria", 7)]
    assert resultado.encontrados == 0 and resultado.nuevos == 0


@pytest.mark.asyncio
async def test_los_leads_ya_auditados_no_cuentan_como_cola(base, monkeypatch):
    """Un lead AUDITADO o NO_VENDIBLE ya está clasificado: no hay nada que hacerle."""
    hechos = []
    _mockear(monkeypatch, hechos)
    with db.sesion() as s:
        _lead(s, EstadoLead.AUDITADO, "p1")
        _lead(s, EstadoLead.NO_VENDIBLE, "p2")

    assert orquestador.cola_pendiente() == 0
    assert (await orquestador.un_paso()).que == "sin_trabajo"


@pytest.mark.asyncio
async def test_no_reintenta_para_siempre_una_auditoria_que_falla(base, monkeypatch):
    """Con 3 intentos fallidos el lead sale de la cola; si no, el bucle giraría
    sobre el mismo lead roto sin avanzar nunca."""
    hechos = []
    _mockear(monkeypatch, hechos)
    with db.sesion() as s:
        s.add(
            Lead(
                fuente=Fuente.OVERTURE,
                place_id="p1",
                nombre="Roto",
                rubro="gimnasio",
                ciudad="La Plata",
                estado=EstadoLead.ERROR_AUDITORIA,
                intentos_auditoria=3,
            )
        )

    assert orquestador.cola_pendiente() == 0
    assert (await orquestador.un_paso()).que == "sin_trabajo"


# ------------------------------------------------------------------- frenos


@pytest.mark.asyncio
async def test_el_interruptor_del_panel_corta_el_paso(base, monkeypatch):
    hechos = []
    _mockear(monkeypatch, hechos)
    db.encender_agente(False)
    with db.sesion() as s:
        _lead(s, EstadoLead.NUEVO, "p1")

    paso = await orquestador.un_paso()

    assert paso.que == "apagado"
    assert not paso.hubo_trabajo
    assert hechos == []  # no se tocó ninguna etapa


# -------------------------------------------------------------------- bucle


@pytest.mark.asyncio
async def test_un_paso_que_explota_no_mata_el_bucle(base, monkeypatch):
    """La red puede tener un mal día. El bucle tiene que anotar el error y
    seguir vivo."""

    async def revienta(*a, **kw):
        raise RuntimeError("Overture no contesta")

    monkeypatch.setattr(orquestador, "auditar_pendientes", revienta)
    monkeypatch.setattr(orquestador.get_config(), "pausa_esperando_seg", 0)
    with db.sesion() as s:
        _lead(s, EstadoLead.NUEVO, "p1")

    pasos = await orquestador.bucle_de_trabajo(vueltas=2)

    assert [p.que for p in pasos] == ["error", "error"]
    assert "Overture no contesta" in pasos[0].detalle


@pytest.mark.asyncio
async def test_el_bucle_encadena_pasos_sin_esperar_un_timer(base, monkeypatch):
    """Lo que motivó el cambio: con cola, las etapas se hacen seguidas en vez
    de una cada 6 horas."""
    hechos = []
    _mockear(monkeypatch, hechos)
    monkeypatch.setattr(orquestador.get_config(), "pausa_trabajando_seg", 0)
    with db.sesion() as s:
        _lead(s, EstadoLead.NUEVO, "p1")

    async def auditar_y_vaciar(limite):
        hechos.append(("auditoria", limite))
        with db.sesion() as s:
            for lead in s.query(Lead).all():
                lead.estado = EstadoLead.AUDITADO
        return "listo"

    monkeypatch.setattr(orquestador, "auditar_pendientes", auditar_y_vaciar)

    pasos = await orquestador.bucle_de_trabajo(vueltas=2)

    assert [p.que for p in pasos] == ["auditoria", "sin_trabajo"]


@pytest.mark.asyncio
async def test_la_actividad_queda_limpia_despues_de_cada_paso(base, monkeypatch):
    """Si `terminar()` no se llama, el panel muestra "trabajando" para siempre."""
    hechos = []
    _mockear(monkeypatch, hechos)
    with db.sesion() as s:
        _lead(s, EstadoLead.NUEVO, "p1")

    await orquestador.un_paso()

    assert not ACTIVIDAD.ocupado
    assert ACTIVIDAD.ultima_tarea == "Revisando sus webs"


@pytest.mark.asyncio
async def test_la_actividad_no_queda_colgada_si_el_paso_falla(base, monkeypatch):
    hechos = []
    _mockear(monkeypatch, hechos)  # la vuelta sigue con las otras etapas: nada de red

    async def revienta(limite):
        raise RuntimeError("sin red")

    monkeypatch.setattr(orquestador, "auditar_pendientes", revienta)
    monkeypatch.setattr(orquestador.get_config(), "pausa_esperando_seg", 0)
    with db.sesion() as s:
        _lead(s, EstadoLead.NUEVO, "p1")

    await orquestador.bucle_de_trabajo(vueltas=1)

    assert not ACTIVIDAD.ocupado


# ---------------------------------------------- una auditoría rota se nombra


@pytest.mark.asyncio
async def test_si_falla_la_auditoria_el_paso_lo_dice_y_no_prospecta(base, monkeypatch):
    hechos = []
    _mockear(monkeypatch, hechos)

    async def revienta(limite):
        raise RuntimeError("se cayó")

    monkeypatch.setattr(orquestador, "auditar_pendientes", revienta)
    with db.sesion() as s:
        _lead(s, EstadoLead.NUEVO, "p1")

    paso = await orquestador.un_paso()

    assert paso.que == "error"
    assert not paso.hubo_trabajo
    assert paso.fallas == {"auditoria": "se cayó"}
    assert "auditoria: se cayó" in paso.detalle
    assert hechos == []


# ------------------------------------------------------- aviso de estancamiento


def test_la_racha_avisa_una_vez_y_arranca_de_cero_cuando_vuelve_a_andar():
    """A 15 minutos de pausa, un aviso por fallo serían 96 líneas por día."""
    racha = orquestador.RachaDeFallos(tope=3)

    assert racha.fallo("prospeccion", "Overture no contesta") is None
    assert racha.fallo("prospeccion", "Overture no contesta") is None
    assert racha.fallo("prospeccion", "Overture no contesta") is not None
    assert racha.fallo("prospeccion", "Overture no contesta") is None, "no spamea"

    assert racha.anduvo("prospeccion") is not None, "avisa que se recuperó"

    assert racha.fallo("prospeccion", "otra vez") is None
    assert racha.fallo("prospeccion", "otra vez") is None
    assert racha.fallo("prospeccion", "otra vez") is not None, "racha nueva, aviso nuevo"


def test_una_racha_no_contamina_a_otra_etapa():
    racha = orquestador.RachaDeFallos(tope=2)
    assert racha.fallo("prospeccion", "Overture no contesta") is None
    assert racha.fallo("auditoria", "sin red") is None
    assert racha.fallo("prospeccion", "Overture no contesta") is not None
    assert racha.anduvo("auditoria") is None, "nunca se avisó de ésta"


@pytest.mark.asyncio
async def test_a_los_tres_fallos_seguidos_avisa_y_avisa_una_sola_vez(base, monkeypatch, caplog):
    """El bucle atrapaba todo y sólo logueaba cada fallo: una caída persistente
    de Overture o de Supabase reintentaba cada 15 minutos para siempre. Ahora la
    racha deja UN aviso en el log y el panel la ve en `RachaDeFallos.estancadas`."""
    monkeypatch.setattr(orquestador.get_config(), "pausa_esperando_seg", 0)
    monkeypatch.setattr(orquestador.get_config(), "pausa_trabajando_seg", 0)

    async def revienta(limite):
        raise RuntimeError("Overture no contesta")

    monkeypatch.setattr(orquestador, "auditar_pendientes", revienta)
    with db.sesion() as s:
        _lead(s, EstadoLead.NUEVO, "p1")
    racha = orquestador.RachaDeFallos()

    with caplog.at_level("WARNING", logger="leadhunter.orquestador"):
        await orquestador.bucle_de_trabajo(vueltas=5, racha=racha)

    avisos = [r.getMessage() for r in caplog.records if "estancamiento" in r.getMessage()]
    assert len(avisos) == 1, f"un aviso por racha, no uno por fallo: {avisos}"
    assert "auditoria" in avisos[0]
    assert "Overture no contesta" in avisos[0]
    assert [e["etapa"] for e in racha.estancadas()] == ["auditoria"]


@pytest.mark.asyncio
async def test_con_menos_de_tres_fallos_no_molesta(base, monkeypatch, caplog):
    monkeypatch.setattr(orquestador.get_config(), "pausa_esperando_seg", 0)

    async def revienta(limite):
        raise RuntimeError("un mal día")

    monkeypatch.setattr(orquestador, "auditar_pendientes", revienta)
    with db.sesion() as s:
        _lead(s, EstadoLead.NUEVO, "p1")
    racha = orquestador.RachaDeFallos()

    with caplog.at_level("WARNING", logger="leadhunter.orquestador"):
        await orquestador.bucle_de_trabajo(vueltas=2, racha=racha)

    assert not [r for r in caplog.records if "estancamiento" in r.getMessage()]
    assert racha.estancadas() == []


# ------------------------------------------------ el servicio, sin canales


@pytest.mark.asyncio
async def test_el_servicio_levanta_el_bucle_y_le_pasa_la_racha_al_panel(base, monkeypatch):
    from leadhunter.web import app as modulo_web

    hechos = []
    _mockear(monkeypatch, hechos)
    monkeypatch.setattr(orquestador.get_config(), "pausa_trabajando_seg", 3600)
    monkeypatch.setattr(modulo_web, "RACHA", None)

    async def sin_panel(self):
        return None

    monkeypatch.setattr(orquestador.Servicio, "_levantar_panel", sin_panel)
    servicio = orquestador.Servicio()
    with db.sesion() as s:
        _lead(s, EstadoLead.NUEVO, "p1")

    await servicio._al_arrancar()
    try:
        # Una vuelta del loop para que el bucle haga su primer paso.
        for _ in range(20):
            if hechos:
                break
            await asyncio.sleep(0.01)
    finally:
        await servicio._al_parar()

    assert hechos == [("auditoria", 40)]
    assert modulo_web.RACHA is servicio._racha
