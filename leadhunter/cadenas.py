"""Detección de cadenas y franquicias.

Una sucursal de Starbucks no te va a comprar una web: las decisiones digitales
las toma una casa central que ya tiene proveedor. Se marcan con `es_cadena` para
poder filtrarlas de la base, pero no se borran.

Se detectan por dos vías, porque ninguna alcanza sola:

1. **Lista conocida.** Cubre la franquicia que aparece una sola vez en tu zona de
   búsqueda y que la repetición no detectaría.
2. **Nombre repetido en la base.** Cubre la cadena local que no está en ninguna
   lista: si "Tea Connection" aparece en tres esquinas distintas, es una cadena
   aunque nunca hayas oído hablar de ella.
"""

import re
import unicodedata
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from .logging_setup import get_logger
from .models import Lead

log = get_logger(__name__)

# Cuántas sucursales hacen a una cadena. Dos puede ser un local que se mudó o un
# duplicado de datos; tres ya es un patrón.
MINIMO_SUCURSALES = 3

# Franquicias y cadenas argentinas que aparecen seguido en estos rubros.
CADENAS_CONOCIDAS = {
    # Gastronomía
    "cafe martinez",
    "starbucks",
    "havanna",
    "bonafide",
    "the coffee store",
    "tostado cafe club",
    "le pain quotidien",
    "tea connection",
    "green eat",
    "mcdonalds",
    "burger king",
    "subway",
    "mostaza",
    "wendys",
    "kentucky",
    "grido",
    "freddo",
    "persicco",
    "un momento",
    "pani",
    "birkin",
    "almacen de pizzas",
    "pizza hut",
    "dean & dennys",
    "kansas",
    # Otros rubros
    "megatlon",
    "sportclub",
    "always",
    "just fit",
    "smart fit",
    "farmacity",
    "dr ahorro",
    "farmacias del pueblo",
    "pet shop garden",
    "puppis",
    "opticas lutz ferrando",
    "optica avenida",
    "remax",
    "century 21",
    "tizado",
}


def normalizar_nombre(nombre: str) -> str:
    """Baja a minúsculas, saca acentos y puntuación, colapsa espacios.

    'Café Martínez - Palermo' y 'CAFE MARTINEZ' tienen que dar lo mismo.
    """
    sin_acentos = "".join(
        c for c in unicodedata.normalize("NFD", nombre) if unicodedata.category(c) != "Mn"
    )
    limpio = re.sub(r"[^\w\s]", " ", sin_acentos.lower())
    # Sufijos de sucursal que no son parte del nombre de la marca.
    limpio = re.sub(
        r"\b(sucursal|suc|local|filial|palermo|belgrano|recoleta|centro|shopping|"
        r"\d+)\b",
        " ",
        limpio,
    )
    return " ".join(limpio.split())


def es_cadena_conocida(nombre: str) -> bool:
    """True si el nombre corresponde a una franquicia de la lista.

    El match es por **palabras completas**, no por substring suelto. La versión
    anterior preguntaba `c in normalizado`, y eso hacía que "pani" (la cadena)
    matcheara "valido galletitas y panificados": una panadería independiente se
    descartaba como si fuera una franquicia. El costo de un falso positivo acá
    es perder un cliente real, así que conviene errar para el otro lado.
    """
    normalizado = normalizar_nombre(nombre)
    if not normalizado:
        return False
    palabras = normalizado.split()
    for cadena in CADENAS_CONOCIDAS:
        objetivo = cadena.split()
        # La marca tiene que aparecer como secuencia de palabras enteras.
        if any(
            palabras[i : i + len(objetivo)] == objetivo
            for i in range(len(palabras) - len(objetivo) + 1)
        ):
            return True
    return False


def detectar_cadenas(s: Session) -> int:
    """Marca como cadena todo lead que lo sea. Devuelve cuántos marcó.

    Corre sobre la base entera y no sobre la última tanda, porque las sucursales
    de una misma cadena aparecen en corridas distintas: la segunda sucursal de
    algo puede llegar semanas después de la primera.
    """
    leads = list(s.scalars(select(Lead).where(Lead.nombre.is_not(None))))

    # Las sucursales se cuentan DENTRO de cada ciudad, no sobre la base entera.
    # Los nombres genéricos se repiten entre pueblos sin que haya ninguna cadena
    # detrás: tres "Farmacia San Juan" en tres ciudades distintas son tres
    # negocios independientes, y marcarlos como franquicia es tirar tres leads
    # buenos. Tres locales con el mismo nombre en la MISMA ciudad sí es un patrón.
    sucursales_por_ciudad: dict[tuple[str, str], set[str]] = defaultdict(set)
    por_nombre: dict[str, list[Lead]] = defaultdict(list)
    for lead in leads:
        normalizado = normalizar_nombre(lead.nombre or "")
        por_nombre[normalizado].append(lead)
        sucursales_por_ciudad[(normalizado, lead.ciudad)].add(lead.place_id)

    marcados = 0
    for normalizado, grupo in por_nombre.items():
        if not normalizado:
            continue
        conocida = es_cadena_conocida(normalizado)
        for lead in grupo:
            # Se cuentan place_id distintos, no filas: el mismo local traído por
            # dos proveedores no lo convierte en cadena.
            sucursales = len(sucursales_por_ciudad[(normalizado, lead.ciudad)])
            es_cadena = conocida or sucursales >= MINIMO_SUCURSALES
            if lead.es_cadena != es_cadena:
                lead.es_cadena = es_cadena
                if es_cadena:
                    marcados += 1

    if marcados:
        log.info("Marcados %d leads como cadena o franquicia", marcados)
    return marcados
