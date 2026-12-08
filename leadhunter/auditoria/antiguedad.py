"""Señales de que un sitio está viejo, medidas sobre el HTML que ya se descargó.

Vale la misma regla que en `auditor.py`: **todo hallazgo tiene que ser medible**.
"Diseño anticuado" es un juicio estético que un script no puede emitir y que
después nadie puede defender frente al cliente. "El footer dice © 2011", "carga
jQuery 1.7", "la maquetación es con tablas anidadas" y "sirve un .swf" son
hechos que se verifican abriendo el código fuente delante del dueño.

Ninguna de estas señales alcanza sola, y por eso acá hay un puntaje y no una
lista de "si aparece esto, es viejo": un sitio nuevo hecho a mano puede no tener
Open Graph, un CMS moderno puede escupir una tabla, y un plugin puede arrastrar
un jQuery viejo a un sitio de este año.

**Los pesos NO están calibrados contra datos, a diferencia de los de
`puntaje.py`.** Aquéllos salen de medir 14.266 lugares reales; éstos salen de
razonar sobre cuándo dejó de existir cada tecnología. La fecha de muerte es un
dato duro (Flash lo apagó Adobe el 31/12/2020, jQuery 3 salió en junio de 2016,
FrontPage se discontinuó en 2006), pero cuánto pesa cada una para que un dueño
quiera remodelar su web no lo midió nadie todavía. Por eso el
detalle guarda qué señal disparó y con cuántos puntos: sin ese rastro, recalibrar
obliga a volver a bajar el HTML de toda la base.
"""

import re
from datetime import UTC, datetime

from bs4 import BeautifulSoup

# Cuánto suma cada señal. Las de 3 puntos son tecnologías que ya no se pueden
# usar aunque uno quiera; las de 2, cosas que un sitio nuevo puede tener por
# accidente; las de 1, ausencias que también se explican por un sitio simple.
PESOS_ANTIGUEDAD: dict[str, int] = {
    # Adobe apagó Flash el 31/12/2020 y los navegadores lo borraron. Un .swf
    # servido hoy no lo ve nadie: es una página que no se toca desde entonces.
    "flash": 3,
    # <frameset> salió del estándar en HTML5 (2014) y ninguna herramienta lo
    # genera desde hace veinte años.
    "frames": 3,
    # El generador declara la herramienta con la que se armó, y estas ya no
    # existen: no hay forma de que el sitio sea reciente.
    "generador_discontinuado": 3,
    # El CMS sí existe, pero la versión instalada quedó varias mayores atrás.
    "cms_viejo": 2,
    # jQuery 3 salió en junio de 2016. Una 1.x o 2.x es de antes de eso.
    "jquery_viejo": 2,
    # El doctype de HTML5 (`<!doctype html>`) es de 2008 y es lo que emite
    # cualquier herramienta desde ~2011. Un XHTML 1.0 Transitional es anterior.
    "doctype_viejo": 2,
    # Tablas anidadas o con atributos de layout: así se maquetaba antes del CSS.
    "tablas_de_maquetacion": 2,
    # <font>, <center>, bgcolor, <marquee>: HTML de presentación, obsoleto en
    # HTML5.
    "html_de_presentacion": 2,
    # El footer quedó clavado hace cinco años o más. No prueba que la web sea
    # vieja —prueba que nadie la edita—, que a los fines del producto es igual.
    "copyright_viejo": 2,
    "copyright_desactualizado": 1,
    # Open Graph es de 2010 y hoy lo pone cualquier tema, pero una web moderna
    # y austera puede no tenerlo. Es la señal más débil de todas.
    "sin_open_graph": 1,
}

# Umbral y mínimo de señales. NO están calibrados: son una apuesta conservadora.
#
# Cuatro puntos es, en la práctica, "dos señales fuertes" o "una fuerte más una
# floja". El mínimo de dos señales distintas importa más que el número: es lo
# que evita que un único falso positivo —una tabla que sí era de datos, un
# jQuery viejo que arrastró un plugin— mande a un cliente al segmento
# equivocado.
#
# Está elegido para errar por defecto. El costo de un falso positivo es
# decirle "tu web está vieja" a alguien que la rehízo el año pasado, que quema
# el contacto para siempre; el de un falso negativo es un lead que se queda
# donde ya estaba, sin perderse nada, porque los WEB_OK se conservan enteros
# desde la Fase 0. Los dos errores no cuestan lo mismo, así que el umbral no
# tiene por qué estar en el medio.
UMBRAL_WEB_VIEJA = 4
MINIMO_DE_SENIALES = 2

# Antigüedad del copyright, en años, para cada uno de los dos escalones. Cinco
# años son dos rediseños de distancia; dos son "el año pasado no lo tocó nadie",
# que pasa hasta en sitios que se mantienen.
ANIOS_COPYRIGHT_VIEJO = 5
ANIOS_COPYRIGHT_DESACTUALIZADO = 2

# Herramientas que ya no existen. Si el sitio declara una de éstas, no puede
# haberse hecho hace poco: no hay dónde comprarlas ni con qué abrirlas.
GENERADORES_DISCONTINUADOS = (
    "frontpage",  # Microsoft lo discontinuó en 2006
    "dreamweaver",  # firma sólo cuando el sitio se armó a mano con la herramienta
    "adobe muse",  # Adobe lo dio de baja en 2020
    "golive",  # reemplazado por Muse, que también murió
    "netobjects",
    "namo webeditor",
    "pagemill",
    "homesite",
    "microsoft word",  # "Guardar como página web": HTML de 1998
    "microsoft publisher",
    "iweb",  # Apple lo discontinuó en 2011
    "kompozer",
    "nvu",
    "web page maker",
    "arachnophilia",
)

# CMS que siguen vivos: acá no alcanza el nombre, hay que mirar la versión. La
# mayor mínima es la primera que todavía recibe soporte o que es de los últimos
# años; por debajo de eso el sitio está sin actualizar hace mucho.
#
# Ojo con Joomla: su generador ("Joomla! - Open Source Content Management") casi
# nunca trae versión, y en ese caso no se marca nada. Es a propósito: Joomla 5
# es de 2023 y castigar el nombre suelto llenaría el segmento de falsos
# positivos.
VERSION_MINIMA_DE_CMS: dict[str, int] = {
    "wordpress": 5,  # la 5.0 es de diciembre de 2018
    "joomla": 4,  # la 4.0 es de agosto de 2021
    "drupal": 8,  # la 8 es de 2015; las 6 y 7 son de 2008 y 2011
    "typo3": 9,
    "prestashop": 8,
    "concrete5": 9,
    "dotnetnuke": 9,
}

# Marcas de Flash en el HTML crudo. El CLSID es el que Internet Explorer usaba
# para instanciar el plugin y aparece en todos los <object> generados por la
# herramienta de Adobe.
MARCAS_DE_FLASH = (
    ".swf",
    "application/x-shockwave-flash",
    "d27cdb6e-ae6d-11cf-96b8-444553540000",
    "macromedia.com/go/getflashplayer",
)

# HTML de presentación: lo que se usaba para dar formato antes de que CSS fuera
# universal. Todo esto está obsoleto en HTML5.
PATRON_HTML_DE_PRESENTACION = re.compile(
    r"<font[\s>]|<center[\s>]|<marquee[\s>]|<blink[\s>]|\sbgcolor\s*=", re.IGNORECASE
)

# `<frame ` pero no `<iframe `: el iframe sigue siendo válido y lo usa cualquier
# sitio para embeber un mapa o un video. El `<` inmediatamente antes es lo que
# los separa.
PATRON_FRAMES = re.compile(r"<frameset[\s>]|<frame[\s>]", re.IGNORECASE)

# La versión de jQuery aparece en el nombre del archivo ("jquery-1.7.2.min.js")
# o en la ruta del CDN (".../libs/jquery/1.4.2/jquery.min.js"). Las dos formas
# tienen el número pegado al nombre con un separador en el medio.
PATRON_JQUERY = re.compile(r"jquery[.\-/_]?v?(\d+)\.(\d+)", re.IGNORECASE)

# jQuery 3.0 salió en junio de 2016. Todo lo anterior es de antes.
MAYOR_MINIMA_JQUERY = 3

# El año del footer. Se acepta el rango ("© 2008-2012") y se toma el segundo
# número, que es el que dice hasta cuándo lo tocaron.
PATRON_COPYRIGHT = re.compile(
    r"(?:©|&copy;|\(c\)|copyright)[^\d]{0,20}(19\d{2}|20\d{2})"
    r"(?:\s*[-–—/a-z]{1,4}\s*(19\d{2}|20\d{2}))?",
    re.IGNORECASE,
)

# Atributos con los que se maquetaba una tabla. Ninguno tiene que ver con datos.
ATRIBUTOS_DE_LAYOUT = ("cellpadding", "cellspacing", "border", "bgcolor", "background")


def _generador(sopa: BeautifulSoup) -> str:
    """Lo que declara `<meta name="generator">`, o cadena vacía.

    El `name` se busca con regex porque los parsers respetan el case del *valor*
    del atributo, y hay sitios viejos que escriben `name="Generator"`.
    """
    etiqueta = sopa.find("meta", attrs={"name": re.compile(r"^generator$", re.IGNORECASE)})
    if etiqueta is None:
        return ""
    return str(etiqueta.get("content") or "").strip()


def _cms_desactualizado(generador: str) -> bool:
    """True si el generador nombra un CMS vivo en una versión mayor vieja."""
    bajo = generador.lower()
    for nombre, mayor_minima in VERSION_MINIMA_DE_CMS.items():
        if nombre not in bajo:
            continue
        # `\D{0,3}` cubre el espacio y cosas como "WordPress v4.9" o "Drupal 7".
        m = re.search(rf"{re.escape(nombre)}\D{{0,3}}(\d+)", bajo)
        if m and int(m.group(1)) < mayor_minima:
            return True
    return False


def _jquery_viejo(html: str) -> str | None:
    """La versión de jQuery más vieja que carga la página, si es anterior a la 3.

    Se devuelve la versión y no un booleano porque es lo que se guarda en el
    detalle: "carga jQuery 1.7.2" es un hallazgo verificable, "jquery_viejo:
    true" no le sirve a nadie para revisar el criterio después.
    """
    for mayor, menor in PATRON_JQUERY.findall(html):
        if int(mayor) < MAYOR_MINIMA_JQUERY:
            return f"{mayor}.{menor}"
    return None


def _doctype_viejo(html: str) -> bool:
    """True si declara un doctype que no es el de HTML5.

    La ausencia total de doctype NO cuenta: pasa en fragmentos, en sitios
    generados por JS y en páginas nuevas mal armadas. Lo que dice algo es
    declarar explícitamente un XHTML 1.0 o un HTML 4.01.
    """
    m = re.search(r"<!doctype\s+([^>]*)>", html, re.IGNORECASE)
    if m is None:
        return False
    return " ".join(m.group(1).split()).lower() != "html"


def _tablas_de_maquetacion(sopa: BeautifulSoup) -> bool:
    """True si hay al menos una tabla que está ahí para acomodar la página.

    Dos criterios, los dos conservadores:

    1. Una tabla adentro de otra. Nadie anida tablas de datos; se anidaban para
       armar columnas antes de que CSS sirviera para eso.
    2. Una tabla sin ningún `<th>` y con atributos de layout. El `<th>` es lo
       que distingue una tabla de datos de verdad, y `cellpadding`/`bgcolor` no
       tienen nada que ver con los datos.
    """
    for tabla in sopa.find_all("table"):
        if tabla.find("table") is not None:
            return True
        if tabla.find("th") is None and any(tabla.has_attr(a) for a in ATRIBUTOS_DE_LAYOUT):
            return True
    return False


def _anio_de_copyright(texto_plano: str) -> int | None:
    """El año más reciente que aparece pegado a un aviso de copyright.

    Se toma el máximo y no el primero: hay sitios que arrastran un "© 2009" de
    una plantilla y abajo tienen el año de verdad. El más nuevo es el que
    describe mejor cuándo se tocó la página por última vez, y además es el
    criterio que menos falsos positivos deja.
    """
    anios: list[int] = []
    for inicio, fin in PATRON_COPYRIGHT.findall(texto_plano):
        anios.extend(int(a) for a in (inicio, fin) if a)
    return max(anios) if anios else None


def _sin_open_graph(sopa: BeautifulSoup) -> bool:
    """True si no hay ni `og:title` ni `og:image`.

    Se miran `property` y `name` porque las dos formas circulan: el estándar usa
    `property`, pero muchísimos temas escriben `name` y los scrapers lo aceptan
    igual.
    """
    patron = re.compile(r"^og:(title|image)$", re.IGNORECASE)
    for atributo in ("property", "name"):
        if sopa.find("meta", attrs={atributo: patron}) is not None:
            return False
    return True


def senales_de_antiguedad(sopa: BeautifulSoup, html: str, texto_plano: str) -> dict:
    """Todo lo que el HTML ya descargado dice sobre la edad del sitio.

    No cuesta ninguna request extra: se corre sobre la misma respuesta que el
    auditor usa para el resto del diagnóstico.

    Devuelve claves listas para mezclar en `detalle_diagnostico`, con las
    señales como diccionario `nombre -> puntos` y no como lista. El peso queda
    grabado junto al hallazgo a propósito: cuando los pesos se recalibren con
    datos reales, va a hacer falta saber con qué números se decidió cada caso
    viejo para poder comparar, y eso no se puede reconstruir después.
    """
    html_bajo = html.lower()
    senales: dict[str, int] = {}
    extra: dict = {}

    if any(m in html_bajo for m in MARCAS_DE_FLASH):
        senales["flash"] = PESOS_ANTIGUEDAD["flash"]
    if PATRON_FRAMES.search(html):
        senales["frames"] = PESOS_ANTIGUEDAD["frames"]
    if _doctype_viejo(html):
        senales["doctype_viejo"] = PESOS_ANTIGUEDAD["doctype_viejo"]
    if PATRON_HTML_DE_PRESENTACION.search(html):
        senales["html_de_presentacion"] = PESOS_ANTIGUEDAD["html_de_presentacion"]
    if _tablas_de_maquetacion(sopa):
        senales["tablas_de_maquetacion"] = PESOS_ANTIGUEDAD["tablas_de_maquetacion"]
    if _sin_open_graph(sopa):
        senales["sin_open_graph"] = PESOS_ANTIGUEDAD["sin_open_graph"]

    if version := _jquery_viejo(html):
        senales["jquery_viejo"] = PESOS_ANTIGUEDAD["jquery_viejo"]
        extra["jquery_version"] = version

    if generador := _generador(sopa):
        extra["generador"] = generador[:120]
        bajo = generador.lower()
        if any(g in bajo for g in GENERADORES_DISCONTINUADOS):
            senales["generador_discontinuado"] = PESOS_ANTIGUEDAD["generador_discontinuado"]
        elif _cms_desactualizado(generador):
            senales["cms_viejo"] = PESOS_ANTIGUEDAD["cms_viejo"]

    if (anio := _anio_de_copyright(texto_plano)) is not None:
        extra["anio_copyright"] = anio
        atraso = datetime.now(UTC).year - anio
        if atraso >= ANIOS_COPYRIGHT_VIEJO:
            senales["copyright_viejo"] = PESOS_ANTIGUEDAD["copyright_viejo"]
        elif atraso >= ANIOS_COPYRIGHT_DESACTUALIZADO:
            senales["copyright_desactualizado"] = PESOS_ANTIGUEDAD["copyright_desactualizado"]

    return {
        "senales_antiguedad": senales,
        "puntaje_antiguedad": sum(senales.values()),
        **extra,
    }


def es_web_vieja(detalle: dict) -> bool:
    """Veredicto a partir del detalle ya guardado.

    Se lee del detalle y no de los objetos de BeautifulSoup para que
    `reparar.py` pueda recalcular el criterio sobre lo que hay en la base sin
    volver a parsear, y para que cambiar el umbral no obligue a tocar el
    auditor.
    """
    senales = detalle.get("senales_antiguedad")
    if not isinstance(senales, dict) or len(senales) < MINIMO_DE_SENIALES:
        return False
    puntaje = detalle.get("puntaje_antiguedad")
    if not isinstance(puntaje, int):  # detalles viejos, de antes de esta fase
        puntaje = sum(v for v in senales.values() if isinstance(v, int))
    return puntaje >= UMBRAL_WEB_VIEJA
