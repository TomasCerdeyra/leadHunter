"""API del panel de control.

Corre dentro del mismo proceso que el bucle de trabajo, así que "apagar el
agente" desde el navegador lo frena en la vuelta siguiente, sin reiniciar nada.

Escucha sólo en 127.0.0.1 por defecto: el panel no pide contraseña porque no está
expuesto a la red. Si algún día querés entrar desde el celular, lo correcto es
llegar por Tailscale y no abrir el puerto.
"""

import io
import tempfile
import zipfile
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field, StrictBool, StrictInt
from sqlalchemy import String, cast, func, literal, or_, select
from sqlalchemy.orm import joinedload

from .. import objetivos as objetivos_mod
from ..actividad import ACTIVIDAD
from ..config import get_config
from ..db import (
    ETAPAS_EN_PAUSA,
    agente_encendido,
    encender_agente,
    pausas_desde_texto,
    tamanio_base_mb,
)
from ..logging_setup import get_logger
from ..models import ESCALA_VITALIDAD, Ajuste, Contacto, Diagnostico, EstadoLead, Lead, Visto
from ..prospeccion.etiquetas import etiqueta_rubro
from .estado_base import BaseCaida, base, como_dict

log = get_logger(__name__)

DIRECTORIO = Path(__file__).parent
LIMITE_SUPABASE_MB = 500
# Most markers the map draws at once. A city swept whole is a few thousand
# businesses; past this the browser slows down and the dots hide each other.
TOPE_MAPA = 5000

# La `RachaDeFallos` del bucle, la inyecta el orquestador al arrancar. Si el
# panel corre solo (`leadhunter panel`) queda en None y no se muestra nada.
RACHA = None


class CambioAgente(BaseModel):
    encendido: bool


class NuevoObjetivo(BaseModel):
    # Un objetivo es una ciudad: se barre entera y el rubro sale de la
    # categoría de cada negocio.
    ciudad: str


class CambioObjetivo(BaseModel):
    ciudad: str
    activo: bool


class CambioEtapa(BaseModel):
    etapa: str
    pausada: bool


class TopesGoogle(BaseModel):
    # Strict: `true` is not 1, and "yes" is not an acceptance of a charge.
    diario: StrictInt
    mensual: StrictInt
    # Required to go past Google's free tier: see `cuota.guardar_topes_google`.
    acepto_cobro: StrictBool = False


class PaisElegido(BaseModel):
    # A two-letter code, or "" for every country (see `pais.guardar_pais`).
    pais: str = Field(max_length=2)


class LargarAccion(BaseModel):
    # Simulacro por defecto: si el navegador manda un cuerpo incompleto o una
    # versión vieja del panel se olvida el campo, lo que pasa es nada, no un
    # borrado. El default seguro va acá y no sólo en la pantalla.
    simulacro: bool = True
    parametros: dict[str, str | int | None] = {}


def _usuario_de_red(url: str) -> str:
    """The profile handle of an Instagram/Facebook URL, without the query string.

    "https://www.instagram.com/clubgym?igsh=x" -> "clubgym";
    "https://www.facebook.com/profile.php?id=123" -> "123" (numeric profile).
    """
    partes = urlsplit(url if "://" in url else f"https://{url}")
    segmentos = [x for x in partes.path.split("/") if x]
    if segmentos and segmentos[0] == "profile.php":
        return parse_qs(partes.query).get("id", ["profile.php"])[0]
    # facebook.com/pages/<name>/<id> and /people/<name>/<id>: the name says more.
    if len(segmentos) > 1 and segmentos[0] in ("pages", "people", "p"):
        segmentos = segmentos[1:]
    return segmentos[0].lstrip("@") if segmentos else partes.netloc


def _red(detalle: dict | None, tipo: str) -> dict | None:
    """One social profile of a lead, the verified one first, or None."""
    detalle = detalle or {}
    for clave, verificada in (("redes_verificadas", True), ("redes", False)):
        redes = detalle.get(clave)
        url = redes.get(tipo) if isinstance(redes, dict) else None
        if isinstance(url, str) and url.strip():
            return {"url": url, "usuario": _usuario_de_red(url.strip()), "verificada": verificada}
    return None


# Cómo se llama cada etapa del bucle cuando hay que mostrarla.
ETAPAS = {
    "auditoria": ("Revisar sus webs", "Entra al sitio de cada negocio y le busca el contacto."),
}


def crear_app() -> FastAPI:
    from .seguridad import AutenticacionBasica, verificar_configuracion

    c_inicial = get_config()
    # Antes de levantar nada: si el panel quedaría accesible desde afuera sin
    # contraseña, mejor no arrancar que arrancar abierto.
    verificar_configuracion(c_inicial)

    app = FastAPI(title="LeadHunter", docs_url="/api/docs")

    from .barrido import router as rutas_de_barrido

    app.include_router(rutas_de_barrido)

    if c_inicial.panel_password:
        app.add_middleware(
            AutenticacionBasica,
            usuario=c_inicial.panel_usuario,
            password=c_inicial.panel_password,
        )
        log.info("Panel protegido con contraseña (usuario %r)", c_inicial.panel_usuario)

    # --------------------------------------------------- la base no responde

    @app.exception_handler(BaseCaida)
    async def base_caida(request, exc: BaseCaida):
        """503 con cuerpo JSON, y no el 500 que dejaba la pantalla en blanco.

        503 y no 500 porque el panel no está roto: está caído lo que el panel
        consulta, y esa diferencia es justo la que el dueño necesita para saber
        si tiene que llamar a un programador o entrar a Supabase. Y con cuerpo
        —mismo formato que `base` en el resumen— porque un código de estado
        pelado no se puede pintar: el front necesita el detalle y los pasos para
        armar el cartel.

        Va como manejador global y no como try/except en cada endpoint para que
        el que se escriba mañana no pueda olvidárselo: alcanza con tocar la base
        adentro de `base()`.
        """
        return JSONResponse(status_code=503, content=como_dict(exc))

    # ------------------------------------------------------------- panel

    @app.get("/", include_in_schema=False)
    def panel():
        return FileResponse(DIRECTORIO / "panel.html")

    # ------------------------------------------------------------- estado

    @app.get("/api/resumen")
    def resumen():
        """Todo lo que el panel necesita para pintarse de una sola vez.

        Es el único endpoint que NO contesta 503 con la base caída, y a
        propósito: es el que pinta el encabezado, el proveedor y los
        objetivos, y nada de eso sale de la base. Si contestara 503 como el resto, la pantalla quedaría igual de
        vacía que el día que Supabase pausó el proyecto.

        Lo que sí sale de la base viaja en `null` cuando no se pudo leer.
        `null` y 0 son cosas distintas: 0 es "la base contestó y no hay nada".
        `base.disponible` dice cuál de las dos.
        """
        from .barrido import BARRIDO

        c = get_config()
        objetivos = objetivos_mod.cargar()

        # Todo lo que no necesita base se arma primero y se devuelve pase lo que
        # pase: es exactamente lo que el dueño necesita para saber si el agente
        # está bien configurado, y es lo que se perdía con el 500.
        salida = {
            "agente": {
                # None = no se pudo leer. El interruptor vive en la tabla
                # `ajustes`, así que con la base caída no se sabe si está
                # prendido ni se puede tocar, y el panel lo tiene que decir.
                "encendido": None,
                "proveedor": str(c.proveedor),
            },
            "actividad": ACTIVIDAD.como_dict(),
            "cola": None,
            "trabajo": {
                "objetivos_totales": len(objetivos),
                # The sweep launched from the «Barrido» section, if any.
                "barrido": BARRIDO.como_dict(),
            },
            # None = no se pudo leer (vive en la tabla `ajustes`). Lista vacía =
            # ninguna etapa frenada, que es lo normal.
            "etapas_en_pausa": None,
            # Las etapas que llevan varios fallos seguidos. Lista vacía = todo
            # bien; que sea lista y no un booleano es para poder decir cuál.
            "estancado": RACHA.estancadas() if RACHA is not None else [],
            "embudo": None,
            "descartados": None,
            # Cuántos leads tienen email publicado, y cuántos SÓLO email (sin
            # teléfono). None = no se pudo leer.
            "datos": None,
            "base": {"disponible": True},
        }

        try:
            # Ocho consultas sueltas eran ocho viajes de ida y vuelta a Supabase
            # (~300ms cada uno desde Argentina): el panel tardaba casi 3 segundos
            # en pintarse. Van agrupadas en dos.
            with base() as s:
                # `agente_encendido` abre su propia sesión, pero va adentro del
                # bloque igual: `base()` clasifica todo lo que pase acá adentro,
                # no sólo lo que use esta sesión.
                encendido = agente_encendido()

                agrupados = s.execute(
                    # cast a texto obligatorio: en un UNION, SQLAlchemy aplica el
                    # tipo de la primera consulta a todas las filas, e intentaría
                    # convertir 'CERRADO' a un EstadoLead y explotar.
                    select(
                        literal("estado").label("tipo"),
                        cast(Lead.estado, String).label("clave"),
                        func.count().label("n"),
                    )
                    .group_by(Lead.estado)
                    .union_all(
                        select(
                            literal("descartado"), cast(Visto.motivo, String), func.count()
                        ).group_by(Visto.motivo),
                    )
                ).all()

                embudo, descartados = {}, {}
                destino = {"estado": embudo, "descartado": descartados}
                for tipo, clave, n in agrupados:
                    destino[tipo][str(clave)] = n

                totales = s.execute(
                    select(
                        select(func.count(Lead.id))
                        .where(Lead.contacto_email_id.is_not(None))
                        .scalar_subquery()
                        .label("con_email"),
                        select(func.count(Lead.id)).scalar_subquery().label("n_leads"),
                        select(func.count(Visto.id)).scalar_subquery().label("n_vistos"),
                        # La cola del bucle va acá adentro y no en su propia
                        # consulta: este endpoint se refresca cada 3 segundos
                        # mientras el agente trabaja, y cada viaje suelto a
                        # Supabase desde Argentina son ~300ms que se notan en la
                        # pantalla.
                        select(func.count(Lead.id))
                        .where(
                            or_(
                                Lead.estado == EstadoLead.NUEVO,
                                Lead.estado == EstadoLead.ERROR_AUDITORIA,
                            ),
                            Lead.intentos_auditoria < 3,
                        )
                        .scalar_subquery()
                        .label("por_auditar"),
                        select(func.count(Lead.id))
                        .where(
                            Lead.contacto_email_id.is_not(None),
                            Lead.contacto_id.is_(None),
                        )
                        .scalar_subquery()
                        .label("solo_email"),
                        # Las etapas frenadas a mano viajan en la misma consulta:
                        # es una fila de `ajustes`, y leerla suelta sería otro
                        # viaje al pooler en cada refresco. Se muestra en todas
                        # las páginas porque una etapa en pausa explica un
                        # embudo que no se mueve.
                        select(Ajuste.valor)
                        .where(Ajuste.clave == ETAPAS_EN_PAUSA)
                        .scalar_subquery()
                        .label("pausas_crudas"),
                    )
                ).one()

                procesados = (totales.n_leads or 0) + (totales.n_vistos or 0)
                mb = tamanio_base_mb(s)
        except BaseCaida as e:
            salida["base"] = como_dict(e)
            return salida

        salida["agente"]["encendido"] = encendido
        salida["etapas_en_pausa"] = sorted(pausas_desde_texto(totales.pausas_crudas or ""))
        salida["cola"] = {"por_auditar": totales.por_auditar or 0}
        salida["datos"] = {
            "con_email": totales.con_email or 0,
            "solo_email": totales.solo_email or 0,
        }
        salida["embudo"] = {str(k): v for k, v in embudo.items()}
        salida["descartados"] = {str(k): v for k, v in descartados.items()}
        salida["base"] = {
            "disponible": True,
            "mb": round(mb, 1),
            # Only a base that can tell its size is Supabase's, with its 500 MB:
            # a local file has no such limit, and nothing to show.
            "limite_mb": LIMITE_SUPABASE_MB if mb > 0 else None,
            "porcentaje": round(mb / LIMITE_SUPABASE_MB * 100, 1),
            "negocios_procesados": procesados,
        }
        return salida

    @app.post("/api/agente")
    def cambiar_agente(cambio: CambioAgente):
        # El interruptor es una fila de `ajustes`: sin base no hay dónde
        # guardarlo, y contestar "ok" sin haber escrito nada sería mentir.
        with base():
            encender_agente(cambio.encendido)
            return {"encendido": agente_encendido()}

    # --------------------------------------------------------- objetivos

    @app.get("/api/objetivos")
    def listar_objetivos():
        salida = []
        for o in objetivos_mod.cargar():
            salida.append(
                {
                    "ciudad": o.ciudad,
                    "activo": o.activo,
                    "origen": o.origen,
                    "leads_totales": o.leads_totales,
                    "ultima_corrida": o.ultima_corrida,
                    "dias_desde_ultima": o.dias_desde_ultima(),
                    "rubros_completos": len(o.rubros_completos),
                }
            )
        # Los barridos más recientes arriba.
        return sorted(salida, key=lambda o: o["ultima_corrida"] or "", reverse=True)

    @app.post("/api/objetivos")
    async def agregar_objetivo(nuevo: NuevoObjetivo):
        """Agrega una ciudad, verificando antes que sea una ciudad.

        La validación no es paranoia: el panel llegó a guardar "veterinaria"
        como objetivo (un rubro, por un bug del botón de sugerencias), y el
        agente lo geocodificó y salió a barrerlo. Un objetivo basura no falla
        ruidosamente — se queda ocupando lugar en la rotación y devolviendo 0.
        """
        ciudad = nuevo.ciudad.strip()
        if not ciudad:
            raise HTTPException(400, "Falta la ciudad")

        objetivos = objetivos_mod.cargar()
        if any(o.ciudad.lower() == ciudad.lower() for o in objetivos):
            raise HTTPException(409, "Esa ciudad ya está cargada")

        motivo = await objetivos_mod.motivo_por_el_que_no_sirve(ciudad)
        if motivo:
            raise HTTPException(400, motivo)

        objetivos.append(objetivos_mod.Objetivo(ciudad=ciudad))
        objetivos_mod.guardar(objetivos)
        return {"ok": True, "total": len(objetivos)}

    @app.patch("/api/objetivos")
    def cambiar_objetivo(cambio: CambioObjetivo):
        objetivos = objetivos_mod.cargar()
        for o in objetivos:
            if o.ciudad == cambio.ciudad:
                o.activo = cambio.activo
                objetivos_mod.guardar(objetivos)
                return {"ok": True}
        raise HTTPException(404, "No existe esa ciudad en los objetivos")

    @app.delete("/api/objetivos")
    def borrar_objetivo(ciudad: str):
        objetivos = objetivos_mod.cargar()
        quedan = [o for o in objetivos if o.ciudad != ciudad]
        if len(quedan) == len(objetivos):
            raise HTTPException(404, "No existe esa ciudad en los objetivos")
        objetivos_mod.guardar(quedan)
        return {"ok": True}

    # ------------------------------------------------------- rendimiento

    @app.get("/api/rendimiento")
    def rendimiento(minimo: int = 10):
        from ..rendimiento import senales_de_duenio, tablero

        # `tablero` abre su propia sesión; `base()` envuelve el bloque entero,
        # así que igual sale clasificado como "la base no responde".
        with base():
            filas = [
                {
                    "rubro": r.rubro,
                    "ciudad": r.ciudad,
                    "encontrados": r.encontrados,
                    "vendibles": r.vendibles,
                    "tasa": round(r.tasa, 1),
                    "calidad": round(r.calidad, 1),
                }
                for r in tablero(minimo)
            ]
            # Owner signals per rubro (S5): stored data only, no Google request.
            senales = [
                {
                    "rubro": r.rubro,
                    "leads": r.leads,
                    **{x: r.pct(x) for x in r.SENALES},
                    "resenas_sin_dato": r.resenas_sin_dato,
                    "senales_promedio": r.senales_promedio,
                }
                for r in senales_de_duenio(minimo)
            ]

        return {"tablero": filas, "senales_por_rubro": senales}

    @app.get("/api/rubros")
    def rubros():
        """El catálogo que el agente sabe reconocer. No mira la base.

        Se había sacado por no tener pantalla: el desplegable del explorador se
        llena con `/api/facetas`, o sea con los rubros que EXISTEN en la base.
        Vuelve para Configuración, que es la pantalla que tiene que seguir
        contestando "¿qué sabe hacer el agente?" con la base caída.
        """
        from ..prospeccion.rubros import RUBROS

        return [
            {"clave": r.clave, "etiqueta": r.etiqueta, "dolor": r.dolor}
            for r in sorted(RUBROS.values(), key=lambda r: r.etiqueta)
        ]

    # ------------------------------------------------------------- leads

    ORDENES = {
        # "Mejores" son los dos ejes: primero el diagnóstico, después la calidad
        # de la ficha. Ver `leadhunter/puntaje.py`.
        "mejores": (Lead.prioridad.asc(), Lead.puntaje_ficha.desc(), Lead.creado_en.desc()),
        # Sólo el puntaje, ignorando el diagnóstico. Es el orden para la otra
        # pregunta: no "¿a quién le vendo?" sino "¿qué fichas son confiables?",
        # que es la que hay que contestar antes de exportar una base.
        "puntaje": (Lead.puntaje_ficha.desc(), Lead.creado_en.desc()),
        "nuevos": (Lead.creado_en.desc(),),
        "nombre": (Lead.nombre.asc(),),
    }

    # Vitality filter: `models.ESCALA_VITALIDAD` orders it, since SQL cannot
    # order a VARCHAR by it; `>= X` becomes "any of these values".

    def _filtros(
        ciudad: str | None,
        rubro: str | None,
        estado: str | None,
        diagnostico: str | None,
        busca: str | None,
        contacto: str | None,
        puntaje_minimo: int = 0,
        vitalidad: str | None = None,
    ) -> list:
        """Las condiciones del explorador, compartidas entre la lista y las facetas.

        En un solo lugar para que los números de los desplegables no puedan
        contradecir a la tabla: si dice "Baradero (665)" tiene que haber 665.
        """
        w = []
        if ciudad:
            w.append(Lead.ciudad == ciudad)
        if rubro:
            w.append(Lead.rubro == rubro)
        if estado:
            w.append(Lead.estado == estado.upper())
        if diagnostico:
            w.append(Lead.diagnostico == diagnostico.upper())
        if busca:
            w.append(Lead.nombre.ilike(f"%{busca.strip()}%"))
        if contacto == "whatsapp":
            w.append(Lead.contacto_id.is_not(None))
        elif contacto == "celular":
            # A number we know is a mobile: WhatsApp works on it.
            w.append(Lead.contacto_id.in_(select(Contacto.id).where(Contacto.es_movil.is_(True))))
        elif contacto == "email":
            w.append(Lead.contacto_email_id.is_not(None))
        elif contacto == "solo_email":
            # Los que tienen email pero no teléfono.
            w.append(Lead.contacto_email_id.is_not(None))
            w.append(Lead.contacto_id.is_(None))
        if puntaje_minimo:
            w.append(Lead.puntaje_ficha >= puntaje_minimo)
        if vitalidad and vitalidad.upper() in ESCALA_VITALIDAD:
            # "De acá para arriba" y no igualdad: la pregunta que se hace uno es
            # "¿de éste ya sé que está vivo?", y eso lo contestan varios valores
            # del enum a la vez.
            desde = ESCALA_VITALIDAD.index(vitalidad.upper())
            w.append(Lead.vitalidad.in_(ESCALA_VITALIDAD[desde:]))
        return w

    @app.get("/api/leads")
    def leads(
        ciudad: str | None = None,
        rubro: str | None = None,
        estado: str | None = None,
        diagnostico: str | None = None,
        busca: str | None = None,
        contacto: str | None = None,
        puntaje_minimo: int = 0,
        vitalidad: str | None = None,
        orden: str = "mejores",
        pagina: int = 1,
        por_pagina: int = 20,
    ):
        """El explorador de leads, paginado.

        Con miles de leads por ciudad, devolverlos todos hacía que el navegador
        dibujara una tabla de varias pantallas y que Supabase mandara megas por
        una pantalla que muestra veinte filas.
        """
        por_pagina = max(1, min(por_pagina, 100))
        pagina = max(1, pagina)
        w = _filtros(ciudad, rubro, estado, diagnostico, busca, contacto, puntaje_minimo, vitalidad)

        with base() as s:
            # `count() OVER ()` da el total SIN una segunda consulta. Con el
            # pooler de Supabase desde Argentina, cada viaje evitado son ~300ms
            # menos en cada cambio de página.
            q = (
                select(Lead, func.count().over().label("total"))
                # Sin esto, leer `l.contacto` y `l.contacto_email` de cada fila
                # dispara una consulta por lead: 20 leads son 40 viajes al
                # pooler de Supabase, ~4,5s por página. Con el JOIN es uno solo.
                # Son relaciones muchos-a-uno, así que el JOIN no multiplica filas
                # ni rompe el LIMIT.
                .options(joinedload(Lead.contacto), joinedload(Lead.contacto_email))
                .where(*w)
                .order_by(*ORDENES.get(orden, ORDENES["mejores"]))
                .limit(por_pagina)
                .offset((pagina - 1) * por_pagina)
            )
            filas = s.execute(q).all()
            total = filas[0].total if filas else 0

            return {
                "total": total,
                "pagina": pagina,
                "por_pagina": por_pagina,
                "paginas": max(1, -(-total // por_pagina)),  # división para arriba
                "items": [
                    {
                        "id": l.id,
                        "nombre": l.nombre,
                        "direccion": l.direccion,
                        "rubro": l.rubro,
                        "rubro_etiqueta": etiqueta_rubro(l.rubro),
                        "ciudad": l.ciudad,
                        "lat": l.lat,
                        "lon": l.lon,
                        "estado": str(l.estado),
                        "diagnostico": str(l.diagnostico) if l.diagnostico else None,
                        "prioridad": l.prioridad,
                        # El otro eje del orden de la cola: `prioridad` dice qué
                        # tan vendible es, `puntaje_ficha` qué tan confiable es
                        # la ficha. Ver `leadhunter/puntaje.py`.
                        "puntaje": l.puntaje_ficha,
                        # Las señales que la etiqueta del diagnóstico no
                        # muestra: si sabemos que sigue vivo (Google incluido),
                        # si el SOLO_REDES tiene un Instagram de verdad (y no una
                        # URL de Facebook numérica que nadie verificó) y si es
                        # sucursal de una cadena.
                        "vitalidad": str(l.vitalidad),
                        "instagram": l.tiene_instagram,
                        "cadena": l.es_cadena,
                        "sitio_web": l.sitio_web,
                        # The audit links a Contacto only to sellable leads;
                        # the rest still show the number Google gave, landline
                        # or mobile, so no phone stays hidden.
                        "telefono": (
                            l.contacto.telefono_e164 if l.contacto else l.telefono_original
                        ),
                        "ambiguo": l.contacto.ambiguo if l.contacto else False,
                        "whatsapp": l.contacto.link_whatsapp_base if l.contacto else None,
                        # Like the phone: a lead the audit did not mark for
                        # contact still shows the address it found.
                        "email": (
                            l.contacto_email.email
                            if l.contacto_email
                            else (l.detalle_diagnostico or {}).get("email")
                            or (l.detalle_diagnostico or {}).get("email_web")
                        ),
                        "advertencia": l.ultimo_error,
                        # The profiles themselves, for the Instagram and
                        # Facebook columns of the grid (S1).
                        "red_instagram": _red(l.detalle_diagnostico, "instagram"),
                        "red_facebook": _red(l.detalle_diagnostico, "facebook"),
                    }
                    for l, _ in filas
                ],
            }

    @app.get("/api/mapa")
    def mapa(
        ciudad: str | None = None,
        rubro: str | None = None,
        estado: str | None = None,
        diagnostico: str | None = None,
        busca: str | None = None,
        contacto: str | None = None,
        puntaje_minimo: int = 0,
        vitalidad: str | None = None,
    ):
        """What the map draws: the filtered leads that have a location, and the
        zone of each city with the cells a zone sweep still has to search.

        Same filters as `/api/leads`, so the map and the list show the same
        businesses. Only the fields a marker needs travel: a few thousand full
        leads would be megabytes for some dots.
        """
        w = _filtros(ciudad, rubro, estado, diagnostico, busca, contacto, puntaje_minimo, vitalidad)
        w += [Lead.lat.is_not(None), Lead.lon.is_not(None)]
        with base() as s:
            filas = s.execute(
                select(
                    Lead.id,
                    Lead.nombre,
                    Lead.rubro,
                    Lead.diagnostico,
                    Lead.puntaje_ficha,
                    Lead.lat,
                    Lead.lon,
                    func.count().over().label("total"),
                )
                .where(*w)
                .order_by(*ORDENES["mejores"])
                .limit(TOPE_MAPA)
            ).all()
        total = filas[0].total if filas else 0

        zonas = []
        for o in objetivos_mod.cargar():
            if ciudad and o.ciudad != ciudad:
                continue
            # Only a zone sweep records which cells it has not searched. A city
            # swept before places were saved has those cells but no box.
            pendientes = o.zona_pendiente if o.ultimo_modo == "zona" else []
            if o.caja or pendientes:
                zonas.append(
                    {
                        "ciudad": o.ciudad,
                        "caja": o.caja,
                        "modo": o.ultimo_modo,
                        "pendientes": pendientes,
                    }
                )
        return {
            "total": total,
            "recortado": total > len(filas),
            "leads": [
                {
                    "id": f.id,
                    "nombre": f.nombre,
                    "rubro_etiqueta": etiqueta_rubro(f.rubro),
                    "diagnostico": str(f.diagnostico) if f.diagnostico else None,
                    "puntaje": f.puntaje_ficha,
                    "lat": f.lat,
                    "lon": f.lon,
                }
                for f in filas
            ],
            "zonas": zonas,
        }

    @app.get("/api/facetas")
    def facetas(ciudad: str | None = None):
        """Qué ciudades y rubros hay, con cuántos leads cada uno.

        Los rubros se filtran por la ciudad elegida: son 182 en total y ofrecer
        los de otra provincia en el desplegable de Baradero no ayuda a nadie.
        """
        with base() as s:
            ciudades = s.execute(
                select(Lead.ciudad, func.count().label("n"))
                .group_by(Lead.ciudad)
                .order_by(func.count().desc())
            ).all()
            q_rubros = select(Lead.rubro, func.count().label("n")).group_by(Lead.rubro)
            if ciudad:
                q_rubros = q_rubros.where(Lead.ciudad == ciudad)
            rubros = s.execute(q_rubros.order_by(func.count().desc())).all()

        from ..prospeccion.rubros import RUBROS

        return {
            "ciudades": [{"valor": c, "n": n} for c, n in ciudades],
            "rubros": [
                {
                    "valor": r,
                    # Catalog rubros have their own name; Google types go
                    # through a fixed translation table (`etiquetas.py`).
                    "etiqueta": etiqueta_rubro(r),
                    "n": n,
                    "propio": r in RUBROS,
                }
                for r, n in rubros
            ],
        }

    # ------------------------------------------- informe y export del dataset

    @app.get("/api/informe")
    def informe(ciudad: str, minimo: int = 3):
        """La brecha digital de una ciudad, por rubro.

        Los porcentajes salen de `exportacion.informe_ciudad` y no de una
        consulta escrita acá: el denominador es la parte delicada —los que no se
        auditaron no cuentan— y ese criterio tiene que vivir en un solo lugar.
        """
        from ..exportacion import informe_ciudad

        with base():
            inf = informe_ciudad(ciudad, minimo=minimo)

        columnas = (
            "rubro",
            "negocios",
            "auditados",
            "sin_web_propia",
            "solo_redes",
            "web_vieja",
            "web_ok",
            "sin_auditar",
        )

        def fila(f) -> dict:
            d = {c: getattr(f, c) for c in columnas}
            d["etiqueta"] = etiqueta_rubro(f.rubro)
            # None y no 0 cuando no hay nada auditado: el panel lo pinta "—".
            d["pct"] = None if f.pct_sin_web_propia is None else round(f.pct_sin_web_propia, 1)
            return d

        return {
            "ciudad": inf.ciudad,
            "filas": [fila(f) for f in inf.filas],
            "total": fila(inf.total),
            # El aviso de fuente es parte del número: el informe se le muestra a
            # un tercero y de dónde salió importa (ODbL para las filas de OSM).
            "fuentes": inf.nota_de_fuentes,
        }

    @app.get("/api/exportar")
    def exportar_dataset(
        formato: str = "csv",
        ciudad: str | None = None,
        rubro: str | None = None,
        diagnostico: str | None = None,
        puntaje_minimo: int = 0,
    ):
        """El dataset filtrado, para bajarlo del navegador.

        **La serialización NO se escribe acá.** Pasa entera por
        `leadhunter/exportacion.py`, donde viven el filtro duro
        `FUENTES_EXPORTABLES` (sólo Overture) y la lista explícita de `COLUMNAS`.
        Armarla en este archivo dejaría la regla de licencia afuera del camino
        justo en el archivo que el dueño le pasa a un tercero: una fila de OSM
        adentro obliga a liberar la base entera (ODbL share-alike) y una de
        Google viola sus ToS.

        El CSV baja en un ZIP con el `ATRIBUCION.txt` al lado: las licencias de
        Overture exigen que el aviso viaje con los datos y un CSV no admite una
        cabecera de texto sin romper el parseo. El JSON lo lleva adentro.
        """
        from ..exportacion import ARCHIVO_ATRIBUCION, exportar

        if formato not in ("csv", "json"):
            raise HTTPException(400, f"Formato {formato!r} desconocido. Son csv o json.")
        if diagnostico and diagnostico.upper() not in set(Diagnostico):
            # Se valida en vez de dejarlo pasar: un diagnóstico mal escrito no
            # falla en la consulta, devuelve cero filas — y eso se lee como "no
            # tengo leads de esos" en vez de "escribiste mal el filtro".
            raise HTTPException(400, f"Diagnóstico {diagnostico!r} desconocido")

        with tempfile.TemporaryDirectory() as tmp:
            nombre = f"leads-{date.today():%Y-%m-%d}"
            with base():
                resultado = exportar(
                    Path(tmp) / f"{nombre}.{formato}",
                    formato=formato,
                    rubro=rubro or None,
                    ciudad=ciudad or None,
                    diagnostico=diagnostico.upper() if diagnostico else None,
                    puntaje_minimo=puntaje_minimo,
                )
            if resultado.cantidad == 0:
                raise HTTPException(404, "Ningún lead de Overture pasa esos filtros")

            if resultado.archivo_atribucion is None:
                cuerpo = resultado.archivo.read_bytes()
                tipo, archivo = "application/json", f"{nombre}.json"
            else:
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
                    z.write(resultado.archivo, f"{nombre}.csv")
                    z.write(resultado.archivo_atribucion, ARCHIVO_ATRIBUCION)
                cuerpo, tipo, archivo = buffer.getvalue(), "application/zip", f"{nombre}.zip"

        # Se lee entero en memoria y recién ahí se responde: son unos miles de
        # filas, y devolver un FileResponse apuntando al temporal lo dejaría
        # borrado antes de que el navegador termine de bajarlo.
        return Response(
            content=cuerpo,
            media_type=tipo,
            headers={
                "Content-Disposition": f'attachment; filename="{archivo}"',
                "X-Leads-Exportados": str(resultado.cantidad),
            },
        )

    # Desde el panel no se corre una vuelta a mano: se pisaría con lo que el
    # bucle continuo ya está haciendo. Lo que sí se puede es frenar una etapa.
    # Buscar negocios nuevos tiene su propia sección: ver `web/barrido.py`.

    # ------------------------------------------------------ dirigir el bucle

    @app.get("/api/bucle")
    def estado_del_bucle():
        """Qué está haciendo y qué está frenado.

        La parte de objetivos sale de `objetivos.json` y la de etapas de la tabla
        `ajustes`: con la base caída se contesta 200 igual, con `etapas` en
        `null`. Es el mismo criterio que `/api/resumen` — la mitad que se puede
        ver se ve, y la que no, lo dice.
        """
        # Los dos import van acá adentro: `orquestador` arrastra el motor de
        # prospección, y el panel se levanta desde el orquestador — a nivel de
        # módulo sería una importación circular.
        from ..db import etapas_en_pausa
        from ..orquestador import cola_pendiente

        objetivos = objetivos_mod.cargar()

        salida = {
            "actividad": ACTIVIDAD.como_dict(),
            "estancado": RACHA.estancadas() if RACHA is not None else [],
            "objetivos": [
                {
                    "ciudad": o.ciudad,
                    "activo": o.activo,
                    "dias_desde_ultima": o.dias_desde_ultima(),
                }
                for o in objetivos
            ],
            "etapas": None,
        }

        try:
            with base():
                pausadas = etapas_en_pausa()
                # La misma cuenta con la que decide el bucle, no una parecida: si
                # la pantalla dice "12 por revisar" tiene que ser lo que el
                # agente ve.
                por_auditar = cola_pendiente()
        except BaseCaida as e:
            salida["base"] = como_dict(e)
            return salida

        cola = {"auditoria": por_auditar}
        salida["etapas"] = [
            {
                "clave": clave,
                "nombre": nombre,
                "que_hace": que_hace,
                "pausada": clave in pausadas,
                "en_cola": cola[clave],
            }
            for clave, (nombre, que_hace) in ETAPAS.items()
        ]
        return salida

    @app.post("/api/bucle/etapa")
    def pausar_una_etapa(cambio: CambioEtapa):
        """Frena o suelta una etapa sola, sin apagar el agente entero."""
        from ..db import pausar_etapa

        # La pausa vive en la tabla `ajustes`: sin base no hay dónde escribirla,
        # y contestar "ok" sin haber guardado nada dejaría al dueño creyendo que
        # la etapa está frenada mientras sigue corriendo.
        with base():
            try:
                pausadas = pausar_etapa(cambio.etapa, cambio.pausada)
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
        return {"ok": True, "pausadas": sorted(pausadas)}

    # ------------------------------------------------------- configuración

    def _topes() -> dict:
        from ..cuota import GRATIS_POR_MES, hay_topes_propios, topes_google

        c = get_config()
        diario, mensual = topes_google()
        return {
            "diario": diario,
            "mensual": mensual,
            "gratis_por_mes": GRATIS_POR_MES,
            "paga": mensual > GRATIS_POR_MES,
            "propios": hay_topes_propios(),
            "recomendado": {"diario": c.google_cuota_diaria, "mensual": c.google_cuota_mensual},
        }

    @app.get("/api/config/google")
    def ver_topes_google():
        with base():
            return _topes()

    @app.post("/api/config/google")
    def cambiar_topes_google(topes: TopesGoogle):
        from ..cuota import guardar_topes_google

        with base():
            try:
                guardar_topes_google(topes.diario, topes.mensual, topes.acepto_cobro)
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
            return _topes()

    @app.delete("/api/config/google")
    def recomendar_topes_google():
        from ..cuota import borrar_topes_google

        with base():
            borrar_topes_google()
            return _topes()

    def _pais() -> dict:
        from ..pais import pais_de_busqueda, pais_desde_panel, paises_validos

        return {
            "pais": pais_de_busqueda(),
            "desde_panel": pais_desde_panel(),
            "paises": paises_validos(),
        }

    @app.get("/api/config/pais")
    def ver_pais():
        with base():
            return _pais()

    @app.post("/api/config/pais")
    def cambiar_pais(elegido: PaisElegido):
        from ..pais import guardar_pais

        with base():
            try:
                guardar_pais(elegido.pais)
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
            return _pais()

    @app.delete("/api/config/pais")
    def olvidar_pais():
        from ..pais import borrar_pais

        with base():
            borrar_pais()
            return _pais()

    # ------------------------------------------------------------- acciones

    def _opciones(fuente: str) -> list[dict]:
        """El desplegable de un campo. Lo arma el servidor porque es el que sabe.

        Las ciudades son las de los objetivos y no las del catálogo entero: son
        las que tienen datos en la base, que es lo único con lo que estas
        acciones pueden trabajar.
        """
        if fuente == "ciudades":
            return [{"valor": o.ciudad, "etiqueta": o.ciudad} for o in objetivos_mod.cargar()]
        if fuente == "rubros":
            from ..prospeccion.rubros import RUBROS

            return [
                {"valor": r.clave, "etiqueta": r.etiqueta}
                for r in sorted(RUBROS.values(), key=lambda r: r.etiqueta)
            ]
        return []

    def _ficha_de_accion(accion, s, hay_base: bool) -> dict:
        """La acción como la ve la pantalla, con el motivo por el que no se puede.

        Que el motivo viaje junto al botón es lo que evita el peor caso: apretar
        y que falle. Una acción sin su API key o con la base caída sale
        deshabilitada y diciendo qué le falta.
        """
        if accion.necesita_base and not hay_base:
            motivo = "La base no responde y esta acción la necesita."
        else:
            motivo = accion.requisito() if accion.requisito else None

        return {
            "clave": accion.clave,
            "nombre": accion.nombre,
            "que_hace": accion.que_hace,
            "consecuencia": accion.consecuencia,
            "escribe": accion.escribe,
            "simulacro": accion.simulacro,
            "tarda": accion.tarda,
            "costo": accion.costo(s) if accion.costo else "",
            "disponible": motivo is None,
            "motivo": motivo or "",
            "campos": [
                {
                    "clave": c.clave,
                    "etiqueta": c.etiqueta,
                    "tipo": c.tipo,
                    "por_defecto": c.por_defecto,
                    "ayuda": c.ayuda,
                    "opciones": _opciones(c.fuente),
                }
                for c in accion.campos
            ],
        }

    @app.get("/api/acciones")
    def listar_acciones():
        """El catálogo entero: lo que se puede hacer, y lo que no y por qué.

        Contesta 200 con la base caída a propósito, igual que `/api/resumen`: lo
        que hay que decir en ese momento es "estas cuatro no se pueden ahora, y
        éste es el motivo", y un 503 dejaría la pantalla vacía.
        """
        from .acciones import ACCIONES, CORRIDAS, EN_OTRA_PAGINA, LO_HACE_EL_BUCLE, SOLO_TERMINAL

        try:
            with base() as s:
                # Una consulta trivial y explícita: abrir la sesión no conecta
                # con nadie (SQLAlchemy lo hace en la primera consulta), así que
                # sin esto una base caída se descubriría recién adentro del aviso
                # de costo de una acción, y sólo de esa.
                s.execute(select(literal(1))).scalar()
                acciones = [_ficha_de_accion(a, s, True) for a in ACCIONES.values()]
                estado_base = {"disponible": True}
        except BaseCaida as e:
            acciones = [_ficha_de_accion(a, None, False) for a in ACCIONES.values()]
            estado_base = como_dict(e)

        return {
            "acciones": acciones,
            "corrida": CORRIDAS.como_dict(),
            # Mismo formato que en `/api/resumen`: el front ya sabe pintar el
            # cartel de base caída con esta llave, venga del endpoint que venga.
            "base": estado_base,
            # Lo que NO tiene botón, con el comando de terminal al lado. Sin esto
            # el dueño se queda sin saber si falta el botón o si hay un motivo.
            "lo_hace_el_bucle": LO_HACE_EL_BUCLE,
            "solo_terminal": SOLO_TERMINAL,
            "en_otra_pagina": EN_OTRA_PAGINA,
        }

    @app.get("/api/acciones/estado")
    def estado_de_la_accion():
        """Cómo viene la que está corriendo. Es lo que la página pregunta cada
        par de segundos, así que no toca la base."""
        from .acciones import CORRIDAS

        return CORRIDAS.como_dict()

    @app.post("/api/acciones/{clave}", status_code=202)
    def largar_accion(clave: str, pedido: LargarAccion):
        """Larga la acción y contesta enseguida. El progreso se pregunta aparte.

        202 y no 200: lo que se devuelve es "la agarré", no "la terminé". Un
        `rediagnosticar` son varios minutos y sostener el request todo ese rato
        deja al navegador con la rueda girando y se corta solo con cualquier
        proxy en el medio.
        """
        from .acciones import ACCIONES, CORRIDAS, Contexto

        accion = ACCIONES.get(clave)
        if accion is None:
            raise HTTPException(404, f"No existe la acción {clave!r}")

        motivo = accion.requisito() if accion.requisito else None
        if motivo:
            raise HTTPException(400, motivo)
        if accion.necesita_base:
            # Se comprueba ANTES de largar el hilo: con la base caída, el error
            # saldría dentro de la corrida y el panel lo mostraría como "la
            # acción falló", cuando lo que pasa es que Supabase no responde.
            with base() as s:
                s.execute(select(literal(1))).scalar()

        simulacro = pedido.simulacro and accion.simulacro
        ctx = Contexto(dict(pedido.parametros), simulacro, CORRIDAS.progreso)
        if not CORRIDAS.largar(accion, ctx):
            raise HTTPException(
                409,
                "Ya hay una acción corriendo. Esperá a que termine: dos a la vez "
                "se pisan entre ellas.",
            )
        log.info("Acción %s largada desde el panel (simulacro=%s)", clave, simulacro)
        return {"ok": True, "clave": clave, "simulacro": simulacro}

    # Acá vivía GET /api/salud, el tamaño de cada tabla de Postgres. No lo
    # mostraba ninguna pantalla, y la decisión que habilita —"¿me estoy quedando
    # sin base?"— ya la contesta la tarjeta con los MB sobre el límite del plan.

    return app
