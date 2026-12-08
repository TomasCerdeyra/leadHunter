"""Tablero de rendimiento por nicho.

La pregunta que contesta: *¿qué conviene prospectar?* No todos los rubros ni
todas las ciudades rinden igual, y la intuición engaña. Hay que medirlo.

La métrica que importa no es cuántos negocios encontrás sino **qué porcentaje
termina siendo un lead vendible**. Un rubro que devuelve 500 negocios con web
propia vale menos que uno que devuelve 60 sin web y con teléfono.

Con esto se pueden probar hipótesis concretas: ¿los pueblos chicos tienen más
negocios sin web que las capitales? ¿Los rubros de oficio rinden más que los
gastronómicos? El tablero contesta con datos de tus propias corridas.
"""

import re
from dataclasses import dataclass

from sqlalchemy import func, select

from .db import sesion
from .logging_setup import get_logger
from .models import Contacto, Diagnostico, EstadoLead, Lead, Visto

log = get_logger(__name__)

# Estados que significan "este lead sirve".
#
# NO_VENDIBLE queda afuera a propósito. Los WEB_OK ahora se conservan en `leads`
# en vez de irse a `vistos`, así que siguen contando en `encontrados` (el
# denominador no se movió) pero no pueden contar como vendibles: si contaran, la
# tasa de conversión subiría sola el día que dejamos de archivarlos, sin que
# hubiera cambiado un solo resultado real.
ESTADOS_UTILES = (EstadoLead.AUDITADO,)


@dataclass
class Rendimiento:
    rubro: str
    ciudad: str
    encontrados: int = 0
    vendibles: int = 0
    solo_redes: int = 0
    sin_web: int = 0

    @property
    def tasa(self) -> float:
        """Porcentaje de negocios encontrados que terminaron siendo leads."""
        return (self.vendibles / self.encontrados * 100) if self.encontrados else 0.0

    @property
    def calidad(self) -> float:
        """Porcentaje de los leads que son de los diagnósticos que mejor convierten."""
        return ((self.solo_redes + self.sin_web) / self.vendibles * 100) if self.vendibles else 0.0


def tablero(minimo_encontrados: int = 10) -> list[Rendimiento]:
    """Rendimiento de cada combinación rubro+ciudad ya prospectada, mejor primero.

    `minimo_encontrados` filtra las corridas demasiado chicas para sacar
    conclusiones: con 3 negocios, cualquier porcentaje es ruido.

    Ojo con el denominador: los negocios descartados viven en `vistos`, no en
    `leads`. Contando sólo `leads` la tasa daba 100% siempre, porque el
    denominador eran justamente los que habían sobrevivido.
    """
    with sesion() as s:
        # Los descartados también fueron "encontrados": van al denominador.
        descartados_por_nicho = {
            (rubro, ciudad): n
            for rubro, ciudad, n in s.execute(
                select(Visto.rubro, Visto.ciudad, func.count()).group_by(Visto.rubro, Visto.ciudad)
            ).all()
        }
        filas = s.execute(
            select(
                Lead.rubro,
                Lead.ciudad,
                func.count().label("encontrados"),
                func.count().filter(Lead.estado.in_(ESTADOS_UTILES)).label("vendibles"),
                # Los diagnósticos se cuentan sólo sobre los leads vivos: si se
                # contaran sobre todos, entrarían los descartados y la "calidad"
                # podía dar más de 100%.
                func.count()
                .filter(
                    Lead.diagnostico == Diagnostico.SOLO_REDES,
                    Lead.estado.in_(ESTADOS_UTILES),
                )
                .label("solo_redes"),
                func.count()
                .filter(
                    Lead.diagnostico == Diagnostico.SIN_WEB,
                    Lead.estado.in_(ESTADOS_UTILES),
                )
                .label("sin_web"),
            ).group_by(Lead.rubro, Lead.ciudad)
        ).all()

    resultados: list[Rendimiento] = []
    vistos_por_nicho = dict(descartados_por_nicho)

    for f in filas:
        descartados = vistos_por_nicho.pop((f.rubro, f.ciudad), 0)
        resultados.append(
            Rendimiento(
                rubro=f.rubro,
                ciudad=f.ciudad,
                encontrados=f.encontrados + descartados,
                vendibles=f.vendibles,
                solo_redes=f.solo_redes,
                sin_web=f.sin_web,
            )
        )

    # Nichos donde se descartó todo y no quedó ni un lead: son los que peor
    # rinden, y justamente por eso hay que verlos.
    for (rubro, ciudad), descartados in vistos_por_nicho.items():
        resultados.append(Rendimiento(rubro=rubro, ciudad=ciudad, encontrados=descartados))

    return sorted(
        (r for r in resultados if r.encontrados >= minimo_encontrados),
        key=lambda r: -r.tasa,
    )


def sugerir_objetivos(cantidad: int = 5) -> list[tuple[str, str, str]]:
    """Propone qué probar después, en base a lo que ya rindió.

    Es deliberadamente simple: toma los rubros que mejor tasa dieron y sugiere
    llevarlos a las ciudades donde todavía no se probaron. Sin machine learning
    ni nada por el estilo — con este volumen de datos sería humo.
    """
    datos = tablero()
    if not datos:
        return []

    tasa_por_rubro: dict[str, list[float]] = {}
    ciudades: set[str] = set()
    ya_probado: set[tuple[str, str]] = set()

    for r in datos:
        tasa_por_rubro.setdefault(r.rubro, []).append(r.tasa)
        ciudades.add(r.ciudad)
        ya_probado.add((r.rubro, r.ciudad))

    mejores = sorted(tasa_por_rubro, key=lambda k: -sum(tasa_por_rubro[k]) / len(tasa_por_rubro[k]))

    sugerencias: list[tuple[str, str, str]] = []
    for rubro in mejores:
        promedio = sum(tasa_por_rubro[rubro]) / len(tasa_por_rubro[rubro])
        for ciudad in sorted(ciudades):
            if (rubro, ciudad) not in ya_probado:
                sugerencias.append(
                    (rubro, ciudad, f"{rubro} rinde {promedio:.0f}% donde ya se probó")
                )
                if len(sugerencias) >= cantidad:
                    return sugerencias
    return sugerencias


# --------------------------------------------------- owner signals per rubro
#
# Which rubros are more likely to answer with the owner's own number? Nothing
# here proves it: these are signals measured on stored data (no Google
# request). A landline is never an owner signal: it rings at the counter.

# Fewer reviews than this reads as a small business, usually run by its owner.
POCAS_RESENAS = 20

_TITULO = re.compile(r"^(dr|dra|lic|arq|ing|cdor|cdora|prof)(\.\s*|\s+)\w", re.IGNORECASE)
_PALABRA = re.compile(r"[A-ZÁÉÍÓÚÑÜ][a-záéíóúñü]+")

# Capitalised words that name the business, not a person. Two consecutive
# capitalised words outside this list ("María Gómez") look like a person.
_GENERICAS = frozenset(
    """
    la el los las de del y en san santa don doña mi tu su
    club gym gimnasio centro estudio taller almacen almacén kiosco kiosko
    panaderia panadería farmacia ferreteria ferretería pizzeria pizzería
    peluqueria peluquería barberia barbería veterinaria optica óptica
    libreria librería carniceria carnicería verduleria verdulería
    heladeria heladería cafe café bar resto restaurante parrilla hotel
    tienda casa local box crossfit fitness spa estetica estética
    consultorio clinica clínica instituto escuela academia jardin jardín
    agencia inmobiliaria seguros servicio servicios lavadero
    gomeria gomería mecanica mecánica electricidad plomeria plomería
    ingenieria ingeniería arquitectura juridico jurídico contable
    total central industrial general nuevo nueva gran grande super súper
    norte sur este oeste plaza mundo
""".split()
)


def parece_nombre_de_persona(nombre: str | None) -> bool:
    """Does the business name look like a person's? ("Dr. Pérez", "María Gómez").

    A heuristic, not a fact: it errs on the side of saying no.
    """
    if not nombre:
        return False
    texto = nombre.strip()
    if _TITULO.match(texto):
        return True
    palabras = texto.split()
    for a, b in zip(palabras, palabras[1:], strict=False):
        if (
            _PALABRA.fullmatch(a)
            and _PALABRA.fullmatch(b)
            and a.lower() not in _GENERICAS
            and b.lower() not in _GENERICAS
        ):
            return True
    return False


@dataclass
class SenalesRubro:
    rubro: str
    leads: int = 0
    sin_local: int = 0
    celular: int = 0
    pocas_resenas: int = 0
    resenas_sin_dato: int = 0
    sin_web: int = 0
    nombre_persona: int = 0

    SENALES = ("sin_local", "celular", "pocas_resenas", "sin_web", "nombre_persona")

    def pct(self, senal: str) -> float:
        return round(getattr(self, senal) / self.leads * 100, 1) if self.leads else 0.0

    @property
    def senales_promedio(self) -> float:
        """Average number of signals per lead: the ranking key."""
        if not self.leads:
            return 0.0
        return round(sum(getattr(self, x) for x in self.SENALES) / self.leads, 2)


def senales_de_duenio(minimo_leads: int = 10) -> list[SenalesRubro]:
    """Owner-operated signals per rubro, from stored leads, best first.

    Rubros with fewer than `minimo_leads` leads are left out: with three leads
    any percentage is noise. Names are classified in Python (the heuristic
    does not fit in SQL), so only the columns it needs are read.
    """
    with sesion() as s:
        filas = s.execute(
            select(
                Lead.rubro,
                Lead.nombre,
                Lead.sin_local,
                Lead.cantidad_resenas,
                Lead.sitio_web,
                Contacto.es_movil,
            ).outerjoin(Contacto, Lead.contacto_id == Contacto.id)
        ).all()

    por_rubro: dict[str, SenalesRubro] = {}
    for rubro, nombre, sin_local, resenas, web, es_movil in filas:
        r = por_rubro.setdefault(rubro, SenalesRubro(rubro=rubro))
        r.leads += 1
        r.sin_local += sin_local is True
        # Only a known mobile counts; a landline or no phone never does.
        r.celular += es_movil is True
        if resenas is None:
            r.resenas_sin_dato += 1
        elif resenas < POCAS_RESENAS:
            r.pocas_resenas += 1
        r.sin_web += not (web or "").strip()
        r.nombre_persona += parece_nombre_de_persona(nombre)

    return sorted(
        (r for r in por_rubro.values() if r.leads >= minimo_leads),
        key=lambda r: (-r.senales_promedio, -r.leads, r.rubro),
    )
