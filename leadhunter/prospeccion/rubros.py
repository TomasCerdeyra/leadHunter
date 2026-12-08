"""Catálogo de rubros.

Cada rubro se traduce a dos vocabularios distintos: las etiquetas de OpenStreetMap
y los `includedType` de la Places API. Sin esta tabla habría que hardcodear
`leisure=fitness_centre` en un lado y `gym` en el otro, y cambiar de proveedor
dejaría de ser gratis.

Los rubros elegidos son los que en Argentina suelen tener presencia digital pobre
y a la vez dependen de que los encuentren online.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Rubro:
    clave: str
    etiqueta: str
    # Pares (llave, valor) de OSM. Se combinan con OR.
    tags_osm: list[tuple[str, str]]
    # includedType de la Places API. Only Table A values are accepted
    # (`tipos_google.TABLA_A`); None when Google has no type for the rubro, and
    # then it is searched by `consulta_google` alone.
    tipo_google: str | None
    # Categorías de Overture Maps (su taxonomía propia).
    cats_overture: list[str]
    # Cómo se le pide a Google en lenguaje natural.
    consulta_google: str
    # Why this kind of business needs a website; the panel shows it next to the rubro.
    dolor: str = ""
    sinonimos: list[str] = field(default_factory=list)


RUBROS: dict[str, Rubro] = {
    r.clave: r
    for r in [
        Rubro(
            clave="gimnasio",
            etiqueta="Gimnasios",
            tags_osm=[("leisure", "fitness_centre"), ("leisure", "sports_centre")],
            tipo_google="gym",
            cats_overture=["gym", "fitness_and_recreation", "personal_trainer"],
            consulta_google="gimnasios",
            dolor="la gente busca gimnasio cerca, compara precios y horarios online antes de ir",
            sinonimos=["gym", "crossfit"],
        ),
        Rubro(
            clave="cafeteria",
            etiqueta="Cafeterías",
            tags_osm=[("amenity", "cafe")],
            tipo_google="cafe",
            cats_overture=["cafe", "coffee_shop", "cafeteria"],
            consulta_google="cafeterías de especialidad",
            dolor="dependen de que los descubran por Google Maps y de mostrar la carta",
        ),
        Rubro(
            clave="estetica",
            etiqueta="Estética y peluquería",
            tags_osm=[("shop", "beauty"), ("shop", "hairdresser"), ("leisure", "spa")],
            tipo_google="beauty_salon",
            cats_overture=["beauty_salon", "beauty_and_spa", "hair_salon", "nail_salon", "spa"],
            consulta_google="centros de estética y peluquerías",
            dolor="viven de los turnos; sin web pierden reservas fuera del horario de atención",
        ),
        Rubro(
            clave="restaurante",
            etiqueta="Restaurantes",
            tags_osm=[("amenity", "restaurant")],
            tipo_google="restaurant",
            cats_overture=["restaurant", "pizza_restaurant", "parrilla"],
            consulta_google="restaurantes",
            dolor="necesitan mostrar la carta y tomar reservas sin depender del teléfono",
        ),
        Rubro(
            clave="dentista",
            etiqueta="Odontología",
            tags_osm=[("amenity", "dentist"), ("healthcare", "dentist")],
            tipo_google="dentist",
            cats_overture=["dentist", "dental_clinic", "orthodontist"],
            consulta_google="consultorios odontológicos",
            dolor="los pacientes eligen por confianza; sin web no hay dónde generarla",
        ),
        Rubro(
            clave="veterinaria",
            etiqueta="Veterinarias",
            tags_osm=[("amenity", "veterinary")],
            tipo_google="veterinary_care",
            cats_overture=["veterinarian", "veterinarians", "pet_services"],
            consulta_google="veterinarias",
            dolor="las urgencias se buscan en el celular; hay que aparecer y ser claro con horarios",
        ),
        Rubro(
            clave="inmobiliaria",
            etiqueta="Inmobiliarias",
            tags_osm=[("office", "estate_agent")],
            tipo_google="real_estate_agency",
            cats_overture=["real_estate", "real_estate_agent", "real_estate_service"],
            consulta_google="inmobiliarias",
            dolor="sin web propia dependen enteramente de los portales, que les cobran comisión",
        ),
        Rubro(
            clave="taller",
            etiqueta="Talleres mecánicos",
            tags_osm=[("shop", "car_repair")],
            tipo_google="car_repair",
            cats_overture=["automotive_repair", "auto_repair", "car_repair"],
            consulta_google="talleres mecánicos",
            dolor="se eligen por cercanía y reputación, y eso hoy se busca online",
        ),
        Rubro(
            clave="abogado",
            etiqueta="Estudios jurídicos",
            tags_osm=[("office", "lawyer")],
            tipo_google="lawyer",
            cats_overture=["lawyer", "legal_services"],
            consulta_google="estudios jurídicos",
            dolor="es un rubro donde la web es la credencial de seriedad",
        ),
        Rubro(
            clave="panaderia",
            etiqueta="Panaderías",
            tags_osm=[("shop", "bakery"), ("shop", "pastry")],
            tipo_google="bakery",
            cats_overture=["bakery", "pastry_shop", "patisserie"],
            consulta_google="panaderías y pastelerías",
            dolor="los encargos de tortas y catering se pierden sin un canal online",
        ),
        Rubro(
            clave="indumentaria",
            etiqueta="Indumentaria",
            tags_osm=[("shop", "clothes"), ("shop", "shoes")],
            tipo_google="clothing_store",
            cats_overture=[
                "clothing_store",
                "womens_clothing_store",
                "mens_clothing_store",
                "shoe_store",
            ],
            consulta_google="locales de indumentaria",
            dolor="compiten con el e-commerce sin tener catálogo online propio",
        ),
        Rubro(
            clave="petshop",
            etiqueta="Pet shops",
            tags_osm=[("shop", "pet")],
            tipo_google="pet_store",
            cats_overture=["pet_store", "pet_supplies"],
            consulta_google="pet shops",
            dolor="las compras recurrentes de alimento se van a los que venden online",
        ),
        Rubro(
            clave="optica",
            etiqueta="Ópticas",
            tags_osm=[("shop", "optician")],
            tipo_google=None,  # not in Table A: Google answers 400
            cats_overture=["optometrist", "eyewear_and_opticians", "optician"],
            consulta_google="ópticas",
            dolor="dependen de que los encuentren por zona y obra social",
        ),
        Rubro(
            clave="kinesiologia",
            etiqueta="Kinesiología",
            tags_osm=[("healthcare", "physiotherapist")],
            tipo_google="physiotherapist",
            cats_overture=["physical_therapy", "physiotherapist", "rehabilitation_center"],
            consulta_google="centros de kinesiología",
            dolor="los turnos se piden por WhatsApp; una web ordenada les saca trabajo administrativo",
        ),
        Rubro(
            clave="ferreteria",
            etiqueta="Ferreterías",
            tags_osm=[("shop", "hardware"), ("shop", "doityourself")],
            tipo_google="hardware_store",
            cats_overture=["hardware_store", "home_improvement"],
            consulta_google="ferreterías",
            dolor="pierden ventas frente a cadenas que sí publican stock y precios",
        ),
        # --- Los que aparecieron al barrer la ciudad entera ---
        # No los eligió nadie: salieron de medir qué categorías tienen más
        # negocios con teléfono y sin página. Varias rinden mejor que las que
        # estaban elegidas a mano. El porcentaje del comentario es cuántos no
        # tienen web, medido en La Plata.
        Rubro(
            clave="almacen",
            etiqueta="Almacenes y despensas",
            tags_osm=[("shop", "convenience"), ("shop", "grocery")],
            tipo_google="grocery_store",
            cats_overture=["grocery_store", "convenience_store", "supermarket"],
            consulta_google="almacenes y despensas",
            dolor="el que busca si abren hoy o si tienen delivery no encuentra nada",  # 84% sin web
        ),
        Rubro(
            clave="carniceria",
            etiqueta="Carnicerías",
            tags_osm=[("shop", "butcher")],
            tipo_google="butcher_shop",
            cats_overture=["butcher_shop", "meat_shop"],
            consulta_google="carnicerías",
            dolor="viven del pedido por WhatsApp y de mostrar precios que cambian todas las semanas",  # 79%
        ),
        Rubro(
            clave="barberia",
            etiqueta="Barberías",
            tags_osm=[("shop", "hairdresser")],
            tipo_google="barber_shop",
            cats_overture=["barber", "barbershop"],
            consulta_google="barberías",
            dolor="se trabaja con turno y sin una web para sacarlo se les llena el WhatsApp",  # 72%
        ),
        Rubro(
            clave="bar",
            etiqueta="Bares",
            tags_osm=[("amenity", "bar"), ("amenity", "pub")],
            tipo_google="bar",
            cats_overture=["bar", "pub", "brewery", "wine_bar"],
            consulta_google="bares",
            dolor="la gente decide adónde ir mirando el lugar y la carta desde el celular",  # 72%
        ),
        Rubro(
            clave="dietetica",
            etiqueta="Dietéticas",
            tags_osm=[("shop", "health_food")],
            tipo_google="health_food_store",
            cats_overture=["health_food_store", "herbal_shop", "vitamins_supplements"],
            consulta_google="dietéticas",
            dolor="venden productos que la gente busca por nombre en Google antes de comprar",  # 61%
        ),
        Rubro(
            clave="heladeria",
            etiqueta="Heladerías",
            tags_osm=[("shop", "ice_cream")],
            tipo_google="ice_cream_shop",
            cats_overture=["ice_cream_shop", "gelato"],
            consulta_google="heladerías",
            dolor="dependen del delivery y de que se vean los gustos y los precios",  # 55%
        ),
        Rubro(
            clave="libreria",
            etiqueta="Librerías",
            tags_osm=[("shop", "stationery"), ("shop", "books")],
            tipo_google="book_store",
            cats_overture=["bookstore", "stationery_store", "office_supplies"],
            consulta_google="librerías",
            dolor="en marzo se define el año y el que no aparece online pierde la lista de útiles",  # 51%
        ),
        Rubro(
            clave="imprenta",
            etiqueta="Imprentas",
            tags_osm=[("shop", "copyshop"), ("craft", "printer")],
            tipo_google=None,  # not in Table A: Google answers 400
            cats_overture=["printing_services", "print_shop", "copy_shop"],
            consulta_google="imprentas",
            dolor="les piden presupuesto por trabajo y sin web tienen que explicar todo cada vez",  # 47%
        ),
        Rubro(
            clave="celulares",
            etiqueta="Locales de celulares",
            tags_osm=[("shop", "mobile_phone")],
            tipo_google="cell_phone_store",
            cats_overture=["mobile_phone_store", "electronics_repair"],
            consulta_google="locales de celulares y reparación",
            dolor="compiten con cadenas que sí publican precios y garantía",  # 51%
        ),
        Rubro(
            clave="muebleria",
            etiqueta="Mueblerías",
            tags_osm=[("shop", "furniture")],
            tipo_google="furniture_store",
            cats_overture=["furniture_store", "home_decor"],
            consulta_google="mueblerías",
            dolor="se vende por foto: sin catálogo online la venta no arranca",  # 39%
        ),
    ]
}


def buscar_rubro(clave: str) -> Rubro:
    clave = clave.strip().lower()
    if clave in RUBROS:
        return RUBROS[clave]
    for rubro in RUBROS.values():
        if clave in rubro.sinonimos or clave == rubro.etiqueta.lower():
            return rubro
    disponibles = ", ".join(sorted(RUBROS))
    raise KeyError(f"Rubro desconocido: {clave!r}. Disponibles: {disponibles}")
