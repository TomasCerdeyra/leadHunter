"""Decide, a partir de la categoría de Overture, si un negocio es un lead y de qué rubro.

**Por qué existe este archivo.** La primera versión buscaba por rubro: una
consulta por cada uno de los 15 del catálogo. Medido en La Plata, eso resultó
ser al revés de como conviene:

    1 rubro (gimnasios)      223 resultados
    los 15 rubros juntos   3.709 resultados
    TODO, sin filtrar     12.744 resultados   ← al mismo costo

Lo caro de Overture es bajarse el pedazo de mapa; una vez bajado, filtrar por
categoría no cuesta nada. Buscar 15 rubros por separado era bajarse la misma
ciudad 15 veces. Y peor: sobre los negocios que de verdad sirven —con teléfono
y sin página— los 15 rubros veían el **38%** en La Plata, 32% en Baradero, 30%
en San Pedro.

Entre lo que no se miraba estaban las mejores categorías del listado:
carnicerías (79% sin web), almacenes (84%), barberías (72%), bares (72%).

Así que ahora se barre la zona entera y el rubro se **asigna** después. Lo que
filtra no es una lista blanca de rubros sino esta lista negra: lo que nunca le
va a comprar una página a un desarrollador freelance.
"""

import re
import unicodedata

from .rubros import RUBROS

# Cosas que Overture llama "lugares" y no son clientes posibles. Se filtran en
# la propia consulta SQL para que ni siquiera entren a la base: son ~8.000 de
# los 12.744 lugares de La Plata, y guardarlos sería llenar Supabase con ruido.
#
# El criterio no es "no es un negocio" sino "no le compra una web a un
# freelance": un hospital público y una escuela existen y tienen plata, pero no
# contratan así. Una sucursal bancaria tampoco decide nada a nivel local.
NO_SON_LEADS = [
    # Instituciones y estado
    "school",
    "college",
    "university",
    "hospital",
    "government",
    "public_and",
    "non_profit",
    "embassy",
    "courthouse",
    "police",
    "fire_station",
    "post_office",
    "library",
    "prison",
    # Religión y comunidad
    "church",
    "cathedral",
    "mosque",
    "synagogue",
    "temple",
    "cemetery",
    "funeral",
    # Infraestructura y lugares sin dueño
    "atm",
    "bank",
    "parking",
    "airport",
    "bus_",
    "train_",
    "subway",
    "gas_station",
    "toll",
    "bridge",
    "monument",
    "landmark",
    "park",
    "plaza",
    "beach",
    "lake",
    "river",
    "mountain",
    "forest",
    "island",
    "neighborhood",
    "region",
    "utility",
    "power_",
    "water_",
    "waste_",
    # Cadenas y formatos donde la web nunca la decide la sucursal
    "shopping_center",
    "department_store",
    "chain",
    "franchise",
]


def clausula_sql_excluir(columna: str = "categories.primary") -> str:
    """El `NOT (...)` que saca la basura antes de que entre a la base.

    Va en la consulta y no en Python a propósito: filtrar acá significa no
    traerse ni guardar ~8.000 filas por ciudad que igual se iban a descartar.
    """
    condiciones = " OR ".join(f"lower({columna}) LIKE '%{p}%'" for p in NO_SON_LEADS)
    return f"NOT ({condiciones})"


def _indice_inverso() -> dict[str, str]:
    """categoría de Overture → clave de rubro.

    Se arma dando vuelta el catálogo en vez de mantener una segunda tabla a
    mano: agregar un rubro nuevo con sus `cats_overture` alcanza para que el
    clasificador lo reconozca.
    """
    indice: dict[str, str] = {}
    for rubro in RUBROS.values():
        for cat in rubro.cats_overture:
            indice.setdefault(cat.lower(), rubro.clave)
    return indice


_INDICE = _indice_inverso()


def es_lead(categoria: str | None) -> bool:
    """False si la categoría está en la lista negra.

    Sin categoría se acepta: Overture deja el campo vacío bastante seguido y
    descartar por eso tiraría negocios reales. Ya lo va a filtrar la auditoría
    si no tiene forma de contacto.
    """
    if not categoria:
        return True
    cat = categoria.lower()
    return not any(p in cat for p in NO_SON_LEADS)


# Google types that say nothing about the business. Measured in San Pedro
# (2026-12-03): 285 of 972 leads had one of these as primary type, and 236 of
# them had no specific type in `types` either; only the name tells what they are.
TIPOS_GENERICOS = frozenset(
    {
        "store",
        "service",
        "point_of_interest",
        "establishment",
        "food_store",
        "food",
        "health",
    }
)

# Name stem -> rubro, for leads whose Google type is generic. A stem matches at
# the start of a word of the name (lowercase, no accents). First match wins, so
# the more specific stems go first ("restaurante de pastas" is a restaurant,
# "Kine-Estetic" a physiotherapist). Values are catalog rubro keys or Google
# Table A types (a test checks it), so they group with leads typed by Google.
RUBROS_POR_NOMBRE: tuple[tuple[str, str], ...] = (
    # Not clients: found by name only, kept visible so they can be filtered.
    ("escuela", "school"),
    ("jardin n", "school"),
    ("instituto", "school"),
    ("ministerio", "government_office"),
    ("secretaria de", "government_office"),
    ("prefectura", "government_office"),
    ("jefatura", "government_office"),
    ("municipalidad", "government_office"),
    ("restaurant", "restaurante"),
    ("kine", "kinesiologia"),
    ("barber", "barberia"),
    ("peluquer", "estetica"),
    ("estetica", "estetica"),
    ("belleza", "estetica"),
    ("optica", "optica"),
    ("panader", "panaderia"),
    ("carnicer", "carniceria"),
    ("poller", "carniceria"),
    ("chancher", "carniceria"),
    ("fiambrer", "deli"),
    ("queser", "deli"),
    ("maxikiosco", "almacen"),
    ("kiosco", "almacen"),
    ("almacen", "almacen"),
    ("proveedur", "almacen"),
    ("forrajer", "petshop"),
    ("librer", "libreria"),
    ("imprenta", "imprenta"),
    ("grafica", "imprenta"),
    ("celular", "celulares"),
    ("computacion", "electronics_store"),
    ("compu", "electronics_store"),
    ("informatica", "electronics_store"),
    ("electronica", "electronics_store"),
    ("amoblamiento", "muebleria"),
    ("mueble", "muebleria"),
    ("inmobiliaria", "inmobiliaria"),
    ("escribania", "abogado"),
    ("abogad", "abogado"),
    ("seguros", "insurance_agency"),
    ("cerrajer", "locksmith"),
    ("electricidad", "electrician"),
    ("bicicleter", "bicycle_store"),
    ("laboratorio de analisis", "medical_lab"),
    ("materiales", "building_materials_store"),
    ("sanitarios", "building_materials_store"),
    ("regaleria", "gift_shop"),
    ("deco", "home_goods_store"),
    ("bazar", "home_goods_store"),
    ("marketing", "marketing_consultant"),
    ("catering", "catering_service"),
)


def _sin_acentos(texto: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn"
    )


def rubro_por_nombre(nombre: str | None) -> str | None:
    """Rubro guessed from the business name, or None when no stem matches."""
    if not nombre:
        return None
    texto = _sin_acentos(nombre)
    for raiz, rubro in RUBROS_POR_NOMBRE:
        if re.search(r"(?<![a-z])" + re.escape(raiz), texto):
            return rubro
    return None


def rubro_de_tipo_google(
    tipo: str | None, tipos: list[str] | None = None, nombre: str | None = None
) -> str:
    """Rubro key for a Google place (zone sweep).

    Exact matches only: the rubro whose `tipo_google` or one of whose
    `cats_overture` is the type; otherwise the type itself, like `clasificar`
    does with unknown categories. No partial match: Google types are short
    words ("bar") that appear inside others ("barber_shop").

    When the primary type is generic (`TIPOS_GENERICOS`) or missing, the first
    specific type of `tipos` is used instead, and failing that the name
    (`rubro_por_nombre`). Only if both say nothing does the generic type stay.
    """
    if not tipo or tipo in TIPOS_GENERICOS:
        especifico = next((t for t in tipos or [] if t not in TIPOS_GENERICOS), None)
        if especifico:
            return rubro_de_tipo_google(especifico)
        if por_nombre := rubro_por_nombre(nombre):
            return por_nombre
        return tipo or "otro"
    from . import rubros as catalogo  # read at call time: the catalog can change

    for rubro in catalogo.RUBROS.values():
        if tipo == rubro.tipo_google or tipo in rubro.cats_overture:
            return rubro.clave
    return tipo


def clasificar(categoria: str | None) -> str:
    """Devuelve la clave de rubro para una categoría de Overture.

    Si la categoría no está en el catálogo se devuelve **tal cual**, en vez de
    meter todo en un cajón "otros". Es a propósito: así el tablero de
    rendimiento compara categorías reales y te dice cuál conviene, en vez de
    poder comparar sólo las que alguien eligió a mano de antemano. La que rinda
    se asciende a rubro propio en `rubros.py`.
    """
    if not categoria:
        return "otro"
    cat = categoria.lower()
    if cat in _INDICE:
        return _INDICE[cat]
    # Coincidencia parcial: la taxonomía tiene variantes ('coffee_shop' y
    # 'cafe'), y el catálogo las lista de a una.
    for clave_cat, rubro in _INDICE.items():
        if clave_cat in cat:
            return rubro
    return cat
