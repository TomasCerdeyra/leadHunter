"""Exportador de datasets y de informes de brecha digital.

Éste es el producto de datos: la base relevada sale de acá y no de una consulta
suelta. Todo el diseño del módulo lo decide una sola cosa, que es la licencia de
las fuentes (resumen para usuarios en `docs/aviso-legal.md`):

| Fuente         | Licencia                                  | ¿Sale?           |
|----------------|-------------------------------------------|------------------|
| Overture       | CDLA-Permissive 2.0 / Apache 2.0 / CC0    | Sí, con atribución |
| Overpass (OSM) | ODbL, **share-alike**                     | No               |
| Google Places  | ToS: prohíbe "a listings or directory service" | Nunca       |

Overpass no es que "conviene evitarlo": una base re-empaquetada que contenga
filas de OSM es una *Derivative Database* en los términos de la ODbL, y eso
obliga a publicar la base combinada entera bajo la misma licencia — o sea, a
regalar el producto. Google es peor todavía: sus ToS prohíben explícitamente
armar un directorio con su contenido, y ni siquiera permiten guardarlo más de 30
días (por eso existe `retencion.py`).

Por eso el filtro de fuente **no es un parámetro**. `FUENTES_EXPORTABLES` es una
constante del módulo y se aplica dos veces —en el WHERE de la consulta y otra vez
al armar cada fila—, así que un lead de Overpass no sale ni pasándoselo a mano a
la función de serialización. Cambiar eso requiere editar esta línea a propósito,
que es exactamente lo que se busca.

Las columnas también se eligen a mano, una por una. Nada de volcar el modelo:
el día que alguien agregue una columna nueva a `Lead` no tiene que filtrarse
sola al producto.
"""

import csv
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from .db import get_ajuste, sesion, set_ajuste
from .logging_setup import get_logger
from .models import Diagnostico, Fuente, Lead

log = get_logger(__name__)


# --------------------------------------------------------------------------
# La regla de licencia, en código
# --------------------------------------------------------------------------

# **No agregar fuentes acá sin releer las licencias de la tabla de arriba.** Overpass es ODbL
# share-alike y Google lo prohíbe en sus ToS; las dos cosas están verificadas y
# ninguna depende de cómo se use el archivo después. Que sea un frozenset y no
# un parámetro es deliberado: un parámetro se pasa mal una vez y el error sale
# por mail al comprador.
FUENTES_EXPORTABLES = frozenset({Fuente.OVERTURE})


# --------------------------------------------------------------------------
# Qué columnas van y cuáles no
# --------------------------------------------------------------------------

# Lo que se exporta, en el orden en que se escribe.
#
# El criterio es "qué necesita alguien que compra esto para levantar el teléfono
# y vender", más el diagnóstico, que es el único dato original nuestro y el
# motivo por el que esta base vale más que un archivo de 570.000 empresas a €39.
COLUMNAS = (
    "fuente",  # la licencia se hereda por fila: quien recibe esto tiene que saber de dónde salió
    "nombre",
    "direccion",
    "ciudad",
    "rubro",
    "telefono",
    "sitio_web",  # en un SOLO_REDES es el Instagram: es la evidencia del diagnóstico
    "diagnostico",
    "tiene_instagram",
    "puntaje_ficha",
    "lat",
    "lon",
)

# Lo que queda AFUERA a propósito, y por qué. Está acá y no en un documento
# porque la próxima persona que agregue una columna al modelo va a leer este
# archivo, no el documento.
#
# Por licencia (nunca pueden salir):
#   cualquier fila con fuente=google
#       Contenido de Google. Sus ToS prohíben redistribuirlo y hasta guardarlo
#       más de 30 días.
#   vitalidad
#       Parece dato nuestro y en parte lo es, pero tres de sus valores
#       —GOOGLE_ABIERTO, GOOGLE_ACTIVO y GOOGLE_CERRADO— salen del
#       `businessStatus` y las reseñas de Google. Una columna mixta donde la mitad no puede salir no se
#       "limpia": se saca entera. Adentro sigue sirviendo para priorizar.
#
# Por ser dato interno (no es problema legal, es que no se regala):
#   estado, contacto_id, contacto_email_id
#       El estado del pipeline y las claves internas no le sirven a nadie más.
#
# Por riesgo de opt-out (la razón menos obvia y la más importante):
#   el email de `contactos_email`
#       Un CSV no puede arrastrar un opt-out posterior: el día que alguien pide
#       la baja, el comprador que ya tiene el archivo le sigue escribiendo, y el
#       art. 27 de la Ley 25.326 exige justamente ese mecanismo.
#
# Por ruido, no por regla:
#   detalle_diagnostico
#       Es el rastro interno del auditor y sus claves cambian cada vez que se
#       agrega una señal. Un JSON anidado adentro de una celda de CSV no lo lee
#       nadie.
#   confianza
#       El `confidence` crudo de Overture. `puntaje_ficha` ya lo incorpora, y
#       publicar los dos invita a confundir el número del proveedor con el
#       nuestro.


ARCHIVO_ATRIBUCION = "ATRIBUCION.txt"

# Lo que exigen las tres licencias de Overture, junto. CDLA-Permissive 2.0 pide
# conservar el aviso y pasarlo aguas abajo; Apache 2.0 pide atribución y el
# aviso de licencia; CC0 no pide nada. Cumplir la más exigente cumple las tres,
# y como cada fila hereda la licencia de SU fuente y el archivo puede mezclarlas,
# se nombran las tres.
ATRIBUCION = """\
Atribución de fuentes
=====================

Los datos de negocios de este archivo provienen de Overture Maps Foundation
(https://overturemaps.org), tema `places`.

Cada registro de Overture hereda la licencia de la fuente que lo aportó:

  - Meta y Microsoft ......... CDLA-Permissive 2.0
  - Foursquare ............... Apache License 2.0
  - AllThePlaces ............. CC0 1.0

Las tres son permisivas y ninguna es copyleft. Quien reciba este archivo tiene
que conservar este aviso y trasladarlo si redistribuye los datos.

El campo `diagnostico` NO es de Overture: es una medición propia de LeadHunter
hecha sobre el sitio web declarado por el negocio, y se entrega bajo los
términos que se hayan acordado con quien recibe el archivo.

Este archivo no contiene datos de OpenStreetMap ni de Google Places.


Obligaciones de quien use esta base (Argentina, Ley 25.326)
-----------------------------------------------------------

  - El art. 2 define "dato personal" incluyendo a las personas jurídicas: la
    ley alcanza también a los datos de empresas.
  - El art. 21 exige inscribir la base ante el Registro Nacional de Bases de
    Datos de la AAIP.
  - El art. 27 permite bases con fines publicitarios armadas desde fuentes
    públicas, pero exige un mecanismo de baja (opt-out) en cada comunicación.
"""


# --------------------------------------------------------------------------
# Aviso legal para el dueño de la base: una sola vez
# --------------------------------------------------------------------------

AJUSTE_AVISO_LEGAL = "aviso_legal_export_visto"

# Se muestra una vez y no vuelve a aparecer. La alternativa —repetirlo en cada
# corrida— termina en que nadie lo lee, que es peor que no ponerlo. No corta la
# exportación: es información que hace falta antes de VENDER la base, no antes
# de generar un archivo.
AVISO_LEGAL = """\
Antes de vender esta base: la Ley 25.326 no se reformó (el proyecto de abril de
2026 sigue en comisión) y su art. 2 define dato personal incluyendo a las
personas jurídicas, así que "es B2B" no la esquiva. Para uso propio esto es
manejable. Para vender, el art. 21 exige inscribir la base ante el Registro
Nacional de Bases de Datos de la AAIP y el art. 27 exige un mecanismo de baja en
cada comunicación que salga de ella. Este aviso no se repite; para volver a
verlo, `leadhunter exportar --aviso-legal`.\
"""


def aviso_legal_pendiente() -> bool:
    """True si todavía no se mostró nunca. Se guarda en `ajustes`, no en un archivo."""
    return get_ajuste(AJUSTE_AVISO_LEGAL, "") != "visto"


def marcar_aviso_legal_visto() -> None:
    set_ajuste(AJUSTE_AVISO_LEGAL, "visto")


# --------------------------------------------------------------------------
# Armado de filas
# --------------------------------------------------------------------------


def fila_exportable(lead: Lead) -> dict | None:
    """Un lead como diccionario listo para exportar, o None si su fuente no puede salir.

    El chequeo de fuente está repetido acá aunque la consulta ya filtre: es la
    segunda cerradura. Cualquier camino nuevo que quiera serializar leads —un
    endpoint del panel, un script de una sola vez— pasa por esta función, y la
    regla de licencia viaja con ella en vez de quedarse en el WHERE de una
    consulta que se copió y se editó.
    """
    if lead.fuente not in FUENTES_EXPORTABLES:
        log.warning(
            "Lead %s descartado del export: fuente %s no es exportable", lead.id, lead.fuente
        )
        return None

    # El E.164 normalizado antes que el crudo del proveedor: es trabajo nuestro
    # (ver `auditoria/telefono.py`) y es el formato que se puede marcar sin
    # tocarlo. El original queda de respaldo para los leads que nunca llegaron a
    # la etapa de contacto.
    telefono = lead.contacto.telefono_e164 if lead.contacto else (lead.telefono_original or "")

    return {
        "fuente": str(lead.fuente),
        "nombre": lead.nombre or "",
        "direccion": lead.direccion or "",
        "ciudad": lead.ciudad,
        "rubro": lead.rubro,
        "telefono": telefono,
        "sitio_web": lead.sitio_web or "",
        "diagnostico": str(lead.diagnostico) if lead.diagnostico else "",
        "tiene_instagram": bool(lead.tiene_instagram),
        "puntaje_ficha": lead.puntaje_ficha,
        "lat": lead.lat,
        "lon": lead.lon,
    }


def filas_exportables(leads) -> list[dict]:
    """Filtra y serializa. Lo que no puede salir, no sale — sin avisar dos veces."""
    return [fila for fila in (fila_exportable(l) for l in leads) if fila is not None]


def _consulta(rubro=None, ciudad=None, diagnostico=None, puntaje_minimo=0):
    """El SELECT del export. Nunca sin el filtro de fuente."""
    q = select(Lead).where(Lead.fuente.in_(tuple(FUENTES_EXPORTABLES)))
    if rubro:
        q = q.where(Lead.rubro == rubro)
    if ciudad:
        # Prefijo y no igualdad: las ciudades se guardan como "Baradero, Buenos
        # Aires" (así vienen de los objetivos) y nadie las escribe enteras.
        q = q.where(Lead.ciudad.ilike(f"{ciudad}%"))
    if diagnostico:
        q = q.where(Lead.diagnostico == diagnostico)
    if puntaje_minimo:
        q = q.where(Lead.puntaje_ficha >= puntaje_minimo)
    return q.order_by(Lead.ciudad, Lead.rubro, Lead.puntaje_ficha.desc(), Lead.nombre)


def obtener_filas(
    rubro: str | None = None,
    ciudad: str | None = None,
    diagnostico: Diagnostico | str | None = None,
    puntaje_minimo: int = 0,
) -> list[dict]:
    """Las filas exportables que pasan los filtros. No escribe nada."""
    with sesion() as s:
        leads = list(s.scalars(_consulta(rubro, ciudad, diagnostico, puntaje_minimo)))
        # Se serializa adentro de la sesión: `lead.contacto` es lazy y afuera
        # levanta DetachedInstanceError.
        return filas_exportables(leads)


# --------------------------------------------------------------------------
# Escritura
# --------------------------------------------------------------------------


def _valor_csv(v) -> str:
    """Booleanos como sí/no: esto se abre en una planilla, no lo parsea un programa."""
    if isinstance(v, bool):
        return "si" if v else "no"
    return "" if v is None else str(v)


@dataclass
class Exportacion:
    archivo: Path
    archivo_atribucion: Path | None
    cantidad: int


def exportar(
    destino: str | Path,
    formato: str = "csv",
    rubro: str | None = None,
    ciudad: str | None = None,
    diagnostico: Diagnostico | str | None = None,
    puntaje_minimo: int = 0,
) -> Exportacion:
    """Escribe el dataset filtrado. Devuelve qué archivos quedaron y cuántas filas.

    La atribución viaja distinto según el formato porque los dos tienen que
    poder abrirse solos: el CSV no admite una cabecera de texto sin romper el
    parseo, así que va en un `ATRIBUCION.txt` al lado; el JSON sí, así que va
    adentro y no puede separarse del archivo.
    """
    filas = obtener_filas(rubro, ciudad, diagnostico, puntaje_minimo)
    destino = Path(destino)
    destino.parent.mkdir(parents=True, exist_ok=True)

    if formato == "json":
        cuerpo = {
            "atribucion": ATRIBUCION,
            "generado_en": datetime.now(UTC).isoformat(),
            "cantidad": len(filas),
            "leads": filas,
        }
        destino.write_text(json.dumps(cuerpo, ensure_ascii=False, indent=2), encoding="utf-8")
        atribucion = None
    elif formato == "csv":
        with destino.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNAS)
            w.writeheader()
            for fila in filas:
                w.writerow({k: _valor_csv(fila[k]) for k in COLUMNAS})
        atribucion = destino.parent / ARCHIVO_ATRIBUCION
        atribucion.write_text(ATRIBUCION, encoding="utf-8")
    else:
        raise ValueError(f"Formato desconocido: {formato!r}. Son csv o json.")

    log.info("Exportadas %d filas a %s", len(filas), destino)
    return Exportacion(archivo=destino, archivo_atribucion=atribucion, cantidad=len(filas))


# --------------------------------------------------------------------------
# Informe de brecha digital por ciudad
# --------------------------------------------------------------------------
#
# Éste es el uso que más vale, y no tiene el problema de licencia del export:
# son conteos y porcentajes, no una redistribución de las filas. En términos de
# la ODbL un agregado es un "Produced Work" y no una "Derivative Database", que
# es lo único que dispara el share-alike (la tabla de arriba sólo habla de la
# base re-empaquetada, que es el caso del export). El Produced Work igual pide
# aviso de fuente, así que `nota_de_fuentes` lo arma con las fuentes que
# realmente aportaron filas y no con una lista fija.
#
# Por eso el informe cuenta TODO lo que hay de la ciudad, venga de donde venga.
# Filtrarlo a Overture haría lo contrario de lo que el informe promete: el
# número que se le muestra al dueño de la panadería es "cuántos negocios de tu
# ciudad", no "cuántos de los que encontró un proveedor en particular".


@dataclass
class BrechaRubro:
    """La brecha digital de un rubro en una ciudad."""

    rubro: str
    negocios: int = 0
    sin_web: int = 0
    solo_redes: int = 0
    web_caida: int = 0
    web_deficiente: int = 0
    web_vieja: int = 0
    web_ok: int = 0
    sin_auditar: int = 0

    @property
    def auditados(self) -> int:
        """El denominador honesto.

        Un negocio que todavía no se auditó no es "un negocio con web" ni "sin
        web": no se sabe. Meterlo en el denominador diluye el porcentaje hacia
        abajo y hace que el número más fuerte del proyecto —"el 84 % de los
        almacenes de tu ciudad no tiene web"— sea justamente el que peor se
        defiende cuando alguien pregunta cómo se calculó.
        """
        return self.negocios - self.sin_auditar

    @property
    def sin_web_propia(self) -> int:
        """SIN_WEB + SOLO_REDES: los dos casos son "no tiene página propia"."""
        return self.sin_web + self.solo_redes

    def _pct(self, n: int) -> float | None:
        # None y no 0.0 cuando no hay nada auditado: son cosas distintas y
        # mostrar 0 % invita a concluir algo de una muestra vacía.
        return (n / self.auditados * 100) if self.auditados else None

    @property
    def pct_sin_web_propia(self) -> float | None:
        return self._pct(self.sin_web_propia)

    @property
    def pct_solo_redes(self) -> float | None:
        return self._pct(self.solo_redes)

    @property
    def pct_web_vieja(self) -> float | None:
        return self._pct(self.web_vieja)


# De qué diagnóstico suma cada contador. Un dict y no un if encadenado para que
# agregar un diagnóstico nuevo sea una línea y no se olvide en dos lugares.
_CAMPO_POR_DIAGNOSTICO = {
    Diagnostico.SIN_WEB: "sin_web",
    Diagnostico.SOLO_REDES: "solo_redes",
    Diagnostico.WEB_CAIDA: "web_caida",
    Diagnostico.WEB_DEFICIENTE: "web_deficiente",
    Diagnostico.WEB_VIEJA: "web_vieja",
    Diagnostico.WEB_OK: "web_ok",
}


@dataclass
class Informe:
    ciudad: str
    filas: list[BrechaRubro] = field(default_factory=list)
    total: BrechaRubro = field(default_factory=lambda: BrechaRubro(rubro="TODOS"))
    fuentes: dict[str, int] = field(default_factory=dict)

    @property
    def nota_de_fuentes(self) -> str:
        return nota_de_fuentes(self.fuentes)


def nota_de_fuentes(fuentes: dict[str, int]) -> str:
    """El aviso de fuente que tiene que acompañar al informe.

    Se arma con las fuentes que aportaron filas de verdad. Si entre ellas hay
    OpenStreetMap, la ODbL exige el aviso incluso para un Produced Work — que es
    lo que un agregado es. Google no exige atribución para un conteo (no se
    redistribuye contenido suyo) pero se nombra igual, porque el informe se le
    muestra a un tercero y de dónde salieron los números es parte del número.
    """
    nombres = {
        Fuente.OVERTURE: "Overture Maps Foundation (overturemaps.org)",
        Fuente.OVERPASS: "OpenStreetMap, © colaboradores de OSM, ODbL",
        Fuente.GOOGLE: "Google Places",
        Fuente.MANUAL: "carga manual",
    }
    presentes = [nombres.get(f, f) for f, n in sorted(fuentes.items()) if n]
    if not presentes:
        return ""
    return "Datos de: " + "; ".join(presentes) + ". Diagnóstico web: medición propia."


def informe_ciudad(ciudad: str, minimo: int = 1) -> Informe:
    """Cuántos negocios hay por rubro y qué porcentaje no tiene presencia web.

    `minimo` deja afuera los rubros con menos negocios que eso: con 2 panaderías
    relevadas, cualquier porcentaje es ruido y decirle "el 100 % de las
    panaderías" a alguien es quedar mal en la primera repregunta. El total
    general se calcula sobre TODOS los rubros igual, incluidos los que no
    llegan al mínimo.
    """
    with sesion() as s:
        crudo = s.execute(
            select(Lead.rubro, Lead.diagnostico, Lead.fuente).where(Lead.ciudad.ilike(f"{ciudad}%"))
        ).all()

    por_rubro: dict[str, BrechaRubro] = {}
    total = BrechaRubro(rubro="TODOS")
    fuentes: dict[str, int] = {}

    for rubro, diagnostico, fuente in crudo:
        fila = por_rubro.setdefault(rubro, BrechaRubro(rubro=rubro))
        fuentes[fuente] = fuentes.get(fuente, 0) + 1
        for destino in (fila, total):
            destino.negocios += 1
            if diagnostico is None:
                destino.sin_auditar += 1
            else:
                campo = _CAMPO_POR_DIAGNOSTICO[diagnostico]
                setattr(destino, campo, getattr(destino, campo) + 1)

    filas = sorted(
        (f for f in por_rubro.values() if f.negocios >= minimo),
        # Por cantidad de negocios sin web propia y no por porcentaje: el rubro
        # que más vale trabajar es donde hay más puertas para golpear, no donde
        # el porcentaje es más alto sobre cuatro locales.
        key=lambda f: -f.sin_web_propia,
    )
    return Informe(ciudad=ciudad, filas=filas, total=total, fuentes=fuentes)


def exportar_informe(informe: Informe, destino: str | Path, formato: str = "csv") -> Path:
    """El mismo informe a un archivo, para pegarlo en una propuesta."""
    destino = Path(destino)
    destino.parent.mkdir(parents=True, exist_ok=True)
    columnas = (
        "rubro",
        "negocios",
        "auditados",
        "sin_web_propia",
        "pct_sin_web_propia",
        "solo_redes",
        "sin_web",
        "web_vieja",
        "web_caida",
        "web_deficiente",
        "web_ok",
        "sin_auditar",
    )

    def a_dict(f: BrechaRubro) -> dict:
        d = {c: getattr(f, c) for c in columnas}
        pct = f.pct_sin_web_propia
        d["pct_sin_web_propia"] = None if pct is None else round(pct, 1)
        return d

    cuerpo = [a_dict(f) for f in [*informe.filas, informe.total]]

    if formato == "json":
        destino.write_text(
            json.dumps(
                {
                    "ciudad": informe.ciudad,
                    "fuentes": informe.nota_de_fuentes,
                    "generado_en": datetime.now(UTC).isoformat(),
                    "rubros": cuerpo,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    elif formato == "csv":
        with destino.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=columnas)
            w.writeheader()
            for fila in cuerpo:
                w.writerow({k: _valor_csv(v) for k, v in fila.items()})
    else:
        raise ValueError(f"Formato desconocido: {formato!r}. Son csv o json.")
    return destino
