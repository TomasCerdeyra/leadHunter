"""El explorador de leads del panel: filtros, paginado y ficha.

Con 2.000 leads y 182 rubros, devolverlos todos hacía que Supabase mandara
megas para una pantalla de veinte filas. Lo que se cuida acá es que los filtros
se combinen bien, que el total sea el total (y no el de la página) y que los
números de los desplegables no puedan contradecir a la tabla.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from leadhunter import db
from leadhunter import objetivos as objetivos_mod
from leadhunter.models import (
    Base,
    Contacto,
    ContactoEmail,
    Diagnostico,
    EstadoLead,
    Fuente,
    Lead,
    Vitalidad,
)
from leadhunter.objetivos import Objetivo
from leadhunter.web import crear_app


@pytest.fixture
def cliente(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_Sesion", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(objetivos_mod, "ARCHIVO", tmp_path / "objetivos.json")
    objetivos_mod.guardar([Objetivo(ciudad="Baradero, Buenos Aires")])
    with TestClient(crear_app()) as c:
        yield c


def _sembrar(**kw):
    """Un lead con valores por defecto sensatos; se pisa lo que interese."""
    base = dict(
        fuente=Fuente.OVERTURE,
        nombre="Negocio",
        rubro="almacen",
        ciudad="Baradero, Buenos Aires",
        estado=EstadoLead.AUDITADO,
        diagnostico=Diagnostico.SOLO_REDES,
        prioridad=10,
    )
    return Lead(**{**base, **kw})


@pytest.fixture
def datos(cliente):
    with db.sesion() as s:
        s.add_all(
            [
                _sembrar(place_id="a", nombre="Almacén Don Pepe", rubro="almacen"),
                _sembrar(place_id="b", nombre="Carnicería La Nueva", rubro="carniceria"),
                _sembrar(
                    place_id="c",
                    nombre="Gimnasio Olimpo",
                    rubro="gimnasio",
                    ciudad="La Plata",
                    diagnostico=Diagnostico.SIN_WEB,
                ),
                _sembrar(
                    place_id="d",
                    nombre="Pizzería Napoli",
                    rubro="restaurante",
                    estado=EstadoLead.NUEVO,
                    diagnostico=None,
                ),
            ]
        )
    return cliente


# ---------------------------------------------------------------- filtros


def test_sin_filtros_los_trae_a_todos(datos):
    d = datos.get("/api/leads").json()

    assert d["total"] == 4
    assert len(d["items"]) == 4


def test_filtrar_por_ciudad(datos):
    d = datos.get("/api/leads", params={"ciudad": "La Plata"}).json()

    assert d["total"] == 1
    assert d["items"][0]["nombre"] == "Gimnasio Olimpo"


def test_filtrar_por_rubro(datos):
    d = datos.get("/api/leads", params={"rubro": "carniceria"}).json()

    assert [l["nombre"] for l in d["items"]] == ["Carnicería La Nueva"]


def test_los_filtros_se_combinan(datos):
    """Ciudad Y rubro, no ciudad O rubro."""
    d = datos.get(
        "/api/leads", params={"ciudad": "Baradero, Buenos Aires", "rubro": "gimnasio"}
    ).json()

    assert d["total"] == 0


def test_filtrar_por_diagnostico(datos):
    d = datos.get("/api/leads", params={"diagnostico": "SIN_WEB"}).json()

    assert [l["nombre"] for l in d["items"]] == ["Gimnasio Olimpo"]


def test_filtrar_por_estado(datos):
    d = datos.get("/api/leads", params={"estado": "nuevo"}).json()

    assert [l["nombre"] for l in d["items"]] == ["Pizzería Napoli"]


def test_buscar_por_nombre_no_distingue_mayusculas(datos):
    d = datos.get("/api/leads", params={"busca": "PIZZ"}).json()

    assert [l["nombre"] for l in d["items"]] == ["Pizzería Napoli"]


def test_buscar_es_por_pedazo_de_nombre(datos):
    """Nadie se acuerda del nombre exacto de un negocio que vio una vez."""
    d = datos.get("/api/leads", params={"busca": "don pepe"}).json()

    assert d["total"] == 1


def test_filtrar_por_los_que_tienen_whatsapp(cliente):
    with db.sesion() as s:
        contacto = Contacto(telefono_e164="+5492211234567", es_movil=True, origen="t")
        s.add(contacto)
        s.flush()
        con = _sembrar(place_id="a", nombre="Con teléfono")
        con.contacto = contacto
        s.add_all([con, _sembrar(place_id="b", nombre="Sin teléfono")])

    d = cliente.get("/api/leads", params={"contacto": "whatsapp"}).json()

    assert [l["nombre"] for l in d["items"]] == ["Con teléfono"]


def test_filtrar_los_que_solo_se_alcanzan_por_mail(cliente):
    """Los que tienen email pero no teléfono: sin ese filtro no hay forma de
    verlos en el panel."""
    with db.sesion() as s:
        correo = ContactoEmail(email="dueño@gmail.com", origen="proveedor")
        contacto = Contacto(telefono_e164="+5492211234567", es_movil=True, origen="t")
        s.add_all([correo, contacto])
        s.flush()

        solo_mail = _sembrar(place_id="a", nombre="Solo mail")
        solo_mail.contacto_email = correo
        los_dos = _sembrar(place_id="b", nombre="Mail y teléfono")
        los_dos.contacto_email = correo
        los_dos.contacto = contacto
        s.add_all([solo_mail, los_dos, _sembrar(place_id="c", nombre="Nada")])

    d = cliente.get("/api/leads", params={"contacto": "solo_email"}).json()

    assert [l["nombre"] for l in d["items"]] == ["Solo mail"]


# --------------------------------------------------------------- paginado


@pytest.fixture
def muchos(cliente):
    with db.sesion() as s:
        s.add_all(
            [_sembrar(place_id=f"p{i}", nombre=f"Negocio {i:03}", prioridad=i) for i in range(45)]
        )
    return cliente


def test_el_total_es_el_total_y_no_el_de_la_pagina(muchos):
    """Si `total` contara sólo la página, el paginador diría "1 de 1" siempre."""
    d = muchos.get("/api/leads", params={"por_pagina": 20}).json()

    assert d["total"] == 45
    assert len(d["items"]) == 20
    assert d["paginas"] == 3  # 45 en páginas de 20 son 3, no 2


def test_la_segunda_pagina_no_repite_la_primera(muchos):
    p1 = muchos.get("/api/leads", params={"por_pagina": 20, "pagina": 1}).json()
    p2 = muchos.get("/api/leads", params={"por_pagina": 20, "pagina": 2}).json()

    assert not ({l["id"] for l in p1["items"]} & {l["id"] for l in p2["items"]})


def test_la_ultima_pagina_trae_el_resto(muchos):
    d = muchos.get("/api/leads", params={"por_pagina": 20, "pagina": 3}).json()

    assert len(d["items"]) == 5


def test_una_pagina_pasada_del_final_no_rompe(muchos):
    d = muchos.get("/api/leads", params={"por_pagina": 20, "pagina": 99}).json()

    assert d["items"] == []
    assert d["total"] == 0  # sin filas no hay de dónde sacar el total


def test_no_se_puede_pedir_una_pagina_gigante(muchos):
    """`por_pagina=100000` sería traerse la base entera de un saque."""
    d = muchos.get("/api/leads", params={"por_pagina": 100000}).json()

    assert d["por_pagina"] == 100


def test_una_pagina_cero_o_negativa_se_corrige(muchos):
    assert muchos.get("/api/leads", params={"pagina": 0}).json()["pagina"] == 1
    assert muchos.get("/api/leads", params={"pagina": -5}).json()["pagina"] == 1


def test_el_orden_por_defecto_pone_los_mejores_primero(muchos):
    d = muchos.get("/api/leads", params={"por_pagina": 3}).json()

    assert [l["prioridad"] for l in d["items"]] == [0, 1, 2]


def test_se_puede_ordenar_por_nombre(muchos):
    d = muchos.get("/api/leads", params={"orden": "nombre", "por_pagina": 3}).json()

    assert [l["nombre"] for l in d["items"]] == ["Negocio 000", "Negocio 001", "Negocio 002"]


def test_un_orden_inventado_no_rompe(muchos):
    """Un parámetro raro en la URL no puede tirar el panel abajo."""
    assert muchos.get("/api/leads", params={"orden": "por_color"}).status_code == 200


# ---------------------------------------------------------------- facetas


def test_las_facetas_dicen_cuantos_hay_de_cada_uno(datos):
    d = datos.get("/api/facetas").json()

    ciudades = {c["valor"]: c["n"] for c in d["ciudades"]}
    assert ciudades == {"Baradero, Buenos Aires": 3, "La Plata": 1}


def test_las_ciudades_vienen_de_mayor_a_menor(datos):
    d = datos.get("/api/facetas").json()

    assert d["ciudades"][0]["valor"] == "Baradero, Buenos Aires"


def test_los_rubros_se_filtran_por_la_ciudad_elegida(datos):
    """Son 182 rubros: ofrecer los de otra provincia en el desplegable de
    Baradero sólo estorba."""
    d = datos.get("/api/facetas", params={"ciudad": "La Plata"}).json()

    assert [r["valor"] for r in d["rubros"]] == ["gimnasio"]


def test_los_rubros_del_catalogo_traen_su_nombre_en_castellano(datos):
    d = datos.get("/api/facetas").json()
    por_clave = {r["valor"]: r for r in d["rubros"]}

    assert por_clave["carniceria"]["etiqueta"] == "Carnicerías"
    assert por_clave["carniceria"]["propio"] is True


def test_un_rubro_salido_del_barrido_se_muestra_tal_cual(cliente):
    """Inventarle una traducción a `tattoo_parlor` sería adivinar; se muestra
    la categoría real y se marca que no es del catálogo."""
    with db.sesion() as s:
        s.add(_sembrar(place_id="a", rubro="tattoo_parlor"))

    d = cliente.get("/api/facetas").json()

    assert d["rubros"][0]["etiqueta"] == "tattoo parlor"
    assert d["rubros"][0]["propio"] is False


def test_las_facetas_coinciden_con_lo_que_devuelve_la_lista(datos):
    """Si el desplegable dice "Baradero (3)" tiene que haber 3 en la tabla."""
    facetas = datos.get("/api/facetas").json()
    for c in facetas["ciudades"]:
        total = datos.get("/api/leads", params={"ciudad": c["valor"]}).json()["total"]
        assert total == c["n"], f"{c['valor']} dice {c['n']} pero la lista trae {total}"


# ------------------------------------------------------------------ ficha


def test_la_ficha_trae_los_datos_de_contacto_y_ningun_mensaje(cliente):
    with db.sesion() as s:
        contacto = Contacto(telefono_e164="+5492211234567", es_movil=True, origen="t")
        s.add(contacto)
        s.flush()
        lead = _sembrar(
            place_id="a",
            direccion="San Martín 123",
            sitio_web="https://ejemplo.com",
        )
        lead.contacto = contacto
        lead.contacto_email = ContactoEmail(email="dueño@ejemplo.com", origen="t")
        s.add(lead)

    l = cliente.get("/api/leads").json()["items"][0]

    assert l["direccion"] == "San Martín 123"
    assert l["sitio_web"] == "https://ejemplo.com"
    assert l["telefono"] == "+5492211234567"
    assert l["whatsapp"] and "5492211234567" in l["whatsapp"]
    assert l["email"] == "dueño@ejemplo.com"
    assert "mensaje" not in l


# ------------------------------------------- puntaje de ficha y vitalidad


def test_filtrar_por_puntaje_minimo(cliente):
    """Los dos ejes son distintos: éste recorta por calidad de ficha, no por
    diagnóstico. Ver `leadhunter/puntaje.py`."""
    with db.sesion() as s:
        s.add_all(
            [
                _sembrar(place_id="a", nombre="Ficha completa", puntaje_ficha=72),
                _sembrar(place_id="b", nombre="Ficha pelada", puntaje_ficha=18),
            ]
        )

    d = cliente.get("/api/leads", params={"puntaje_minimo": 40}).json()

    assert [l["nombre"] for l in d["items"]] == ["Ficha completa"]
    assert d["items"][0]["puntaje"] == 72


def test_filtrar_por_vitalidad_es_de_ahi_para_arriba(cliente):
    """La pregunta es "¿de éste ya sé que está vivo?", y eso lo contestan varios
    valores del enum a la vez: pedir WEB_RESPONDE trae también los de más arriba.
    "Abierto" de Google sin reseñas recientes queda abajo: Google marca abierto
    todo lo que nadie reportó cerrado. Una reseña del último año queda arriba."""
    with db.sesion() as s:
        s.add_all(
            [
                _sembrar(place_id="a", nombre="Sin señal", vitalidad=Vitalidad.SIN_SENIAL),
                _sembrar(place_id="b", nombre="Contesta", vitalidad=Vitalidad.WEB_RESPONDE),
                _sembrar(
                    place_id="c", nombre="Google dice abierto", vitalidad=Vitalidad.GOOGLE_ABIERTO
                ),
                _sembrar(place_id="d", nombre="Reseña reciente", vitalidad=Vitalidad.GOOGLE_ACTIVO),
                _sembrar(place_id="e", nombre="Cerrado", vitalidad=Vitalidad.GOOGLE_CERRADO),
            ]
        )

    def nombres(vitalidad):
        d = cliente.get("/api/leads", params={"vitalidad": vitalidad}).json()
        return sorted(l["nombre"] for l in d["items"])

    assert nombres("WEB_RESPONDE") == ["Contesta", "Reseña reciente"]
    assert nombres("GOOGLE_ACTIVO") == ["Reseña reciente"]
    assert nombres("GOOGLE_ABIERTO") == ["Contesta", "Google dice abierto", "Reseña reciente"]


def test_ordenar_por_puntaje_ignora_el_diagnostico(cliente):
    """El orden "mejores" pone el diagnóstico primero; éste es para la otra
    pregunta —qué fichas son confiables— y tiene que dar vuelta el resultado."""
    with db.sesion() as s:
        s.add_all(
            [
                _sembrar(place_id="a", nombre="Mejor lead", prioridad=0, puntaje_ficha=20),
                _sembrar(place_id="b", nombre="Mejor ficha", prioridad=3, puntaje_ficha=80),
            ]
        )

    mejores = cliente.get("/api/leads", params={"orden": "mejores"}).json()
    puntaje = cliente.get("/api/leads", params={"orden": "puntaje"}).json()

    assert [l["nombre"] for l in mejores["items"]] == ["Mejor lead", "Mejor ficha"]
    assert [l["nombre"] for l in puntaje["items"]] == ["Mejor ficha", "Mejor lead"]


def test_la_ficha_trae_la_evidencia_del_diagnostico(cliente):
    """Un SOLO_REDES sin Instagram es un lead cuya única "web" es una URL de
    Facebook que nadie verificó: en la tabla se ve igual que uno bueno."""
    with db.sesion() as s:
        s.add(
            _sembrar(
                place_id="a",
                tiene_instagram=True,
                vitalidad=Vitalidad.WHATSAPP_PUBLICADO,
                es_cadena=True,
            )
        )

    l = cliente.get("/api/leads").json()["items"][0]

    assert l["instagram"] is True
    assert l["vitalidad"] == "WHATSAPP_PUBLICADO"
    assert l["cadena"] is True
    assert "cierre" not in l and "google_estado" not in l
