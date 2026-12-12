"""Auditoría técnica del sitio de un negocio.

Regla de diseño: **todo hallazgo tiene que ser medible**. El roadmap original
hablaba de detectar "diseño anticuado", pero eso es un juicio estético que un
script no puede emitir ni nadie puede defender frente al cliente. Acá cada
problema es una señal binaria o un número: falta el meta viewport, el
certificado está vencido, tardó 12.4 segundos. Algo concreto y verificable.

Se hace UNA sola request por sitio (la home), con User-Agent identificable. No se
scrapea Instagram ni Facebook: bloquean bots agresivamente y el dato que darían
no justifica la fragilidad.
"""

import asyncio
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from ..emails import es_email_util, normalizar_email
from ..logging_setup import get_logger
from ..models import DIAGNOSTICOS_VENDIBLES, PRIORIDAD_DIAGNOSTICO, Diagnostico, Vitalidad
from ..prospeccion.urls import (
    clasificar_url,
    es_hosting_gratuito,
    es_plataforma_ajena,
    filtrar_redes_verificables,
    normalizar_url,
)
from .antiguedad import es_web_vieja, senales_de_antiguedad
from .telefono import (
    extraer_telefonos_de_texto,
    normalizar_telefono,
    numero_desde_link_whatsapp,
    pais_del_telefono,
)

log = get_logger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 LeadHunter/0.1"
)

SEGUNDOS_LENTO = 8.0
TAMANIO_MINIMO_HTML = 1500  # menos que esto es una placeholder, no un sitio

FRASES_EN_CONSTRUCCION = (
    "en construcción",
    "en construccion",
    "próximamente",
    "proximamente",
    "under construction",
    "coming soon",
    "sitio en mantenimiento",
    "página en construcción",
)

# An online store the platform switched off: the domain still answers, but
# there is nothing to buy. Commercially it is the same as having no website.
FRASES_TIENDA_CERRADA = (
    "tienda fue momentáneamente suspendida",
    "tienda fue momentaneamente suspendida",
    "tienda fue dada de baja",
    "tienda se encuentra momentáneamente desactivada",
    "tienda se encuentra momentaneamente desactivada",
)

# Pages a host puts in front of the site to keep bots out. The site is alive
# and someone pays for it, but what we downloaded is the check, not the site:
# judging it ("minimal content", "no viewport") would be judging the wall.
MARCAS_DESAFIO_ANTI_BOT = (
    "checking your browser before accessing",
    "/hcdn-cgi/jschallenge",  # Hostinger
    "cf-browser-verification",
    "/cdn-cgi/challenge-platform",
    "attention required! | cloudflare",
)

# Containers where a JavaScript framework mounts the whole page. Without
# running JavaScript the page looks empty, but it is not.
MONTAJES_DE_JS = ("root", "app", "__next", "__nuxt", "___gatsby", "svelte")
# Site builders whose pages are rendered in the browser.
GENERADORES_CON_JS = ("wix", "hostinger horizons", "v0.app", "framer", "webflow")

MARCAS_DOMINIO_PARKEADO = (
    "this domain is for sale",
    "dominio en venta",
    "buy this domain",
    "domain parking",
    "sedoparking",
    "godaddy.com/domainfind",
    "hugedomains",
    "parkingcrew",
)

# Los links de WhatsApp casi nunca están en un <a href> limpio: viven adentro de
# un onclick, de un widget flotante que arma la URL por JS, de un bloque JSON-LD
# o de la config de un plugin. Buscarlos en el HTML crudo levanta bastantes más
# que parsear sólo los <a>.
PATRON_WHATSAPP = re.compile(
    r"""(?:wa\.me/|api\.whatsapp\.com/send[^"'\s]*?phone=|web\.whatsapp\.com/send[^"'\s]*?phone=)"""
    r"""(\+?\d[\d\s\-]{7,17})""",
    re.IGNORECASE,
)

# Textos de link que suelen llevar a la página con los datos de contacto.
PALABRAS_CONTACTO = ("contacto", "contactanos", "contactenos", "contact", "donde estamos")


# Lo que dice OpenSSL traducido a por qué le importa al dueño del negocio.
# El orden importa: se recorre de arriba abajo y `CERTIFICATE_VERIFY_FAILED`
# aparece en TODOS los mensajes, así que va último o tapa a los específicos.
MOTIVOS_DE_CERTIFICADO = {
    "certificate has expired": "el certificado está vencido",
    "self-signed certificate": "el certificado es casero, no lo firmó nadie",
    "self signed certificate": "el certificado es casero, no lo firmó nadie",
    "Hostname mismatch": "el certificado es de otro dominio",
    "hostname mismatch": "el certificado es de otro dominio",
    "unable to get local issuer": "falta parte de la cadena del certificado",
    "CERTIFICATE_VERIFY_FAILED": "el certificado no es válido",
}


def _es_error_de_certificado(e: BaseException) -> bool:
    """True si lo que falló fue la validación TLS y no la conexión en sí.

    httpx envuelve el error de OpenSSL en un ConnectError, así que hay que
    mirar la cadena de causas y no sólo el tipo de arriba.
    """
    import ssl

    visto: BaseException | None = e
    for _ in range(5):  # la cadena es corta; el tope evita un ciclo infinito
        if visto is None:
            break
        if isinstance(visto, ssl.SSLError):
            return True
        if "SSL" in type(visto).__name__ or "CERTIFICATE_VERIFY_FAILED" in str(visto):
            return True
        visto = visto.__cause__ or visto.__context__
    return False


def _motivo_de_certificado(e: BaseException) -> str:
    """Qué tiene mal el certificado, en criollo.

    Junta el texto de TODA la cadena de excepciones: httpx envuelve el error de
    OpenSSL una o dos veces, y el detalle que sirve ("certificate has expired")
    vive en el eslabón de más abajo, no en el de arriba.
    """
    partes: list[str] = []
    visto: BaseException | None = e
    for _ in range(5):
        if visto is None:
            break
        partes.append(str(visto))
        visto = visto.__cause__ or visto.__context__
    texto = " ".join(partes)

    for marca, explicacion in MOTIVOS_DE_CERTIFICADO.items():
        if marca in texto:
            return explicacion
    return "el certificado no es válido"


# An address inside visible text. `emails.normalizar_email` validates it after.
PATRON_EMAIL_EN_TEXTO = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# "logo@2x.png" looks like an address: retina image names are the usual culprit.
EXTENSIONES_DE_ARCHIVO = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")


@dataclass
class ResultadoAuditoria:
    diagnostico: Diagnostico
    detalle: dict = field(default_factory=dict)
    telefono_e164: str | None = None
    telefono_es_movil: bool = False
    origen_telefono: str = "ninguno"
    redes: dict[str, str] = field(default_factory=dict)
    error: str | None = None

    @property
    def redes_verificadas(self) -> dict[str, str]:
        """Las redes que prueban un perfil real. Ver `urls.perfil_verificable`."""
        return filtrar_redes_verificables(self.redes)

    @property
    def prioridad(self) -> int:
        """Menor es mejor. Un WhatsApp confirmado sube el lead por encima del resto."""
        base = PRIORIDAD_DIAGNOSTICO[self.diagnostico] * 10
        if self.origen_telefono == "link_whatsapp":
            base -= 5  # el link wa.me publicado prueba que el número tiene WhatsApp
        elif not self.telefono_es_movil and self.telefono_e164:
            from .telefono import es_ambiguo_ar

            # Sólo se penaliza la fija cuando *sabemos* que lo es. Un número
            # argentino sin el 9 es ambiguo, no una fija, y castigarlo hundía en
            # la cola a la enorme mayoría de los leads del país.
            if not es_ambiguo_ar(self.telefono_e164):
                base += 3
            else:
                base += 1
        return base

    @property
    def vitalidad(self) -> Vitalidad:
        """Qué prueba de existencia dejó esta auditoría.

        Las dos señales ya se recolectaban, pero terminaban enterradas: el
        `wa.me` sólo aportaba −5 a la prioridad y el "respondió" quedaba dentro
        del JSON de `detalle`, donde no se puede filtrar ni ordenar sin escribir
        SQL distinto para SQLite y para Postgres. Explícitas, se pueden filtrar
        y ordenar desde el panel.

        El `wa.me` implica que el sitio respondió (se lee del HTML descargado),
        así que la escala es acumulativa y no hay que combinar nada.
        """
        if self.origen_telefono == "link_whatsapp":
            return Vitalidad.WHATSAPP_PUBLICADO
        if self.detalle.get("responde"):
            # Vale incluso con un 4xx/5xx: lo que prueba es que hay un host
            # levantado y alguien lo está pagando, no que la página sirva.
            return Vitalidad.WEB_RESPONDE
        return Vitalidad.SIN_SENIAL

    @property
    def es_vendible(self) -> bool:
        """Si hay algo que venderle HOY y forma de llegarle.

        Se consulta el conjunto de `models.py` y no se compara contra WEB_OK
        porque ya no es el único diagnóstico que queda afuera de la cola: los
        WEB_VIEJA también se conservan sin escribirles, a la espera de un prompt
        que hable de remodelar y no de hacer una web de cero.
        """
        return self.diagnostico in DIAGNOSTICOS_VENDIBLES and self.telefono_e164 is not None


def _es_desafio_anti_bot(r: httpx.Response) -> bool:
    # The whole page: Hostinger's challenge script comes after 40 KB of markup.
    html = r.text.lower()
    return any(m in html for m in MARCAS_DESAFIO_ANTI_BOT)


def _armada_con_js(sopa: BeautifulSoup, html_bajo: str, generador: str | None) -> bool:
    if any(sopa.find(id=m) is not None for m in MONTAJES_DE_JS):
        return True
    if "/_next/" in html_bajo or "/_nuxt/" in html_bajo:
        return True
    if any("javascript" in n.get_text(" ").lower() for n in sopa.find_all("noscript")):
        return True
    return any(g in (generador or "").lower() for g in GENERADORES_CON_JS)


class Auditor:
    def __init__(
        self,
        concurrencia: int = 8,
        timeout: float = 15.0,
        pais: str = "AR",
    ) -> None:
        # Last resort, for a business whose country nothing says.
        self._pais = pais or "AR"
        self._timeout = timeout
        self._semaforo = asyncio.Semaphore(concurrencia)
        cabeceras = {"User-Agent": USER_AGENT, "Accept-Language": "es-AR,es;q=0.9"}

        # Dos clientes, y el orden importa. Muchos sitios chicos argentinos
        # tienen el certificado vencido o mal armado, y eso es un HALLAZGO —
        # de los mejores que hay para vender, porque Chrome le pone al visitante
        # un cartel rojo de "sitio no seguro" antes de dejarlo entrar.
        #
        # La versión anterior iba directo con verify=False: podía leer el sitio,
        # pero se enteraba de nada. Los sitios con el certificado roto salían
        # WEB_OK y se descartaban como si estuvieran perfectos.
        #
        # Ahora se pide con verificación primero; si falla por el certificado se
        # reintenta sin verificar y queda anotado por qué.
        self._cliente = httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=cabeceras)
        self._cliente_inseguro = httpx.AsyncClient(
            timeout=timeout, follow_redirects=True, headers=cabeceras, verify=False
        )

    async def cerrar(self) -> None:
        await self._cliente.aclose()
        await self._cliente_inseguro.aclose()

    async def auditar(
        self,
        sitio_web: str | None,
        telefono_original: str | None = None,
        redes_conocidas: dict[str, str] | None = None,
        pais: str | None = None,
    ) -> ResultadoAuditoria:
        """`pais` is the business's country when known (its city's). The phone
        Google gave, written with its +code, says it best and wins."""
        redes = dict(redes_conocidas or {})
        pais = pais_del_telefono(telefono_original) or pais or self._pais

        # Teléfono de arranque: el que dio el proveedor. Puede mejorarse después
        # si el sitio publica un link de WhatsApp.
        telefono, es_movil, origen = None, False, "ninguno"
        if telefono_original and (norm := normalizar_telefono(telefono_original, pais)):
            telefono, es_movil = norm
            origen = "proveedor"

        # --- Sin sitio web ---
        if not sitio_web:
            # SOLO_REDES sólo si el perfil se puede nombrar. Un
            # `facebook.com/<id numérico>` lo genera Meta y no prueba que el
            # dueño haya abierto nada: decirle "vi que tenés Facebook" es
            # afirmar algo que no verificamos. Ese negocio es SIN_WEB.
            verificadas = filtrar_redes_verificables(redes)
            diagnostico = Diagnostico.SOLO_REDES if verificadas else Diagnostico.SIN_WEB
            return ResultadoAuditoria(
                diagnostico=diagnostico,
                detalle={
                    "tiene_web": False,
                    "redes": list(redes),
                    "redes_verificadas": list(verificadas),
                },
                telefono_e164=telefono,
                telefono_es_movil=es_movil,
                origen_telefono=origen,
                redes=redes,
            )

        # --- Con sitio web: se lo mira ---
        async with self._semaforo:
            analisis = await self._analizar_sitio(sitio_web, pais)

        detalle = analisis["detalle"]
        redes.update(analisis["redes"])
        # Every phone the website publishes, exactly as written and even when
        # it cannot be parsed: it may be the owner's mobile in an odd format.
        detalle["telefonos_web"] = list(dict.fromkeys(analisis["telefonos_html"]))

        # Un wa.me publicado en la web es la mejor fuente de teléfono que hay:
        # prueba que ese número tiene WhatsApp activo.
        if analisis["telefono_whatsapp"]:
            telefono, es_movil, origen = analisis["telefono_whatsapp"], True, "link_whatsapp"
        elif telefono is None:
            # The first one that parses: an unreadable first one must not hide
            # a good second one.
            for crudo in analisis["telefonos_html"]:
                if norm := normalizar_telefono(crudo, pais):
                    telefono, es_movil = norm
                    origen = "html_web"
                    break

        diagnostico = self._diagnosticar(detalle)
        # Same rule as a lead with no website at all: a profile that can be
        # named makes it SOLO_REDES.
        if detalle.get("plataforma_ajena") and filtrar_redes_verificables(redes):
            diagnostico = Diagnostico.SOLO_REDES

        return ResultadoAuditoria(
            diagnostico=diagnostico,
            detalle=detalle,
            telefono_e164=telefono,
            telefono_es_movil=es_movil,
            origen_telefono=origen,
            redes=redes,
            error=analisis.get("error"),
        )

    # ------------------------------------------------------------------ web

    async def _analizar_sitio(self, url: str, pais: str | None = None) -> dict:
        pais = pais or self._pais
        url = normalizar_url(url)
        detalle: dict = {"tiene_web": True, "url": url}
        salida = {
            "detalle": detalle,
            "redes": {},
            "telefono_whatsapp": None,
            "telefonos_html": [],
            "emails": [],
        }

        # A directory listing or a booking page is not worth a request: it is
        # not the business's website, whatever it shows.
        if es_plataforma_ajena(url):
            detalle["plataforma_ajena"] = True
            return salida

        inicio = time.monotonic()
        try:
            r = await self._cliente.get(url)
        except httpx.TimeoutException:
            detalle.update(responde=False, motivo="timeout", segundos_carga=self._timeout)
            salida["error"] = "timeout"
            return salida
        except Exception as e:  # noqa: BLE001 - DNS, SSL, conexión rechazada, etc.
            if not _es_error_de_certificado(e):
                detalle.update(responde=False, motivo=type(e).__name__)
                salida["error"] = f"{type(e).__name__}: {e}"[:200]
                return salida
            # El certificado no valida. El sitio igual se mira — sin eso no se
            # podría diagnosticar nada más — pero queda anotado, porque para el
            # visitante esto es un cartel rojo antes de entrar.
            detalle["cert_invalido"] = True
            detalle["cert_motivo"] = _motivo_de_certificado(e)
            try:
                r = await self._cliente_inseguro.get(url)
            except httpx.TimeoutException:
                detalle.update(responde=False, motivo="timeout", segundos_carga=self._timeout)
                salida["error"] = "timeout"
                return salida
            except Exception as e2:  # noqa: BLE001 - ahí sí no hay nada que hacer
                detalle.update(responde=False, motivo=type(e2).__name__)
                salida["error"] = f"{type(e2).__name__}: {e2}"[:200]
                return salida

        segundos = time.monotonic() - inicio

        # The domain only redirects somewhere else: to an Instagram profile or
        # to a page on a platform. Checked before `responde`, because what
        # answered is that platform, not a host the business pays for.
        url_final = str(r.url)
        tipo_final, limpia = clasificar_url(url_final)
        if es_plataforma_ajena(url_final) or (tipo_final and tipo_final != "web"):
            detalle.update(plataforma_ajena=True, url_final=url_final)
            if tipo_final == "whatsapp":
                # A wa.link that lands on WhatsApp: the number it opens is the
                # best phone there is, the owner published it for chatting.
                salida["telefono_whatsapp"] = numero_desde_link_whatsapp(limpia, pais)
            elif tipo_final and tipo_final != "web":
                salida["redes"][tipo_final] = limpia
            return salida

        detalle.update(
            responde=True,
            status=r.status_code,
            segundos_carga=round(segundos, 2),
            url_final=str(r.url),
            https=str(r.url).startswith("https://"),
            lenta=segundos > SEGUNDOS_LENTO,
        )

        if _es_desafio_anti_bot(r):
            detalle.update(bloqueo_anti_bot=True, motivo="bloqueo anti-bot")
            return salida

        if r.status_code >= 400:
            detalle["motivo"] = f"HTTP {r.status_code}"
            return salida

        html = r.text
        detalle["tamanio_html"] = len(html)
        sopa = BeautifulSoup(html, "lxml")
        texto_plano = sopa.get_text(" ", strip=True)
        texto_bajo = texto_plano.lower()
        html_bajo = html.lower()

        # --- Señales medibles ---
        detalle["sin_viewport"] = sopa.find("meta", attrs={"name": "viewport"}) is None
        titulo = sopa.title.string.strip() if sopa.title and sopa.title.string else ""
        detalle["titulo"] = titulo[:120]
        detalle["sin_titulo"] = not titulo
        detalle["sin_descripcion"] = sopa.find("meta", attrs={"name": "description"}) is None
        detalle["palabras"] = len(texto_plano.split())
        frases_construccion = [f for f in FRASES_EN_CONSTRUCCION if f in texto_bajo]
        if frases_construccion:
            # "Próximamente" en el newsletter del pie no es una página en
            # construcción. La señal vale cuando la página es flaca o cuando la
            # frase está en el título/encabezados; si no, una web larga y real
            # terminaba en SIN_WEB por una palabra suelta en el footer.
            encabezados = " ".join(
                h.get_text(" ", strip=True).lower() for h in sopa.find_all(["h1", "h2", "h3"])
            )
            detalle["en_construccion"] = detalle["palabras"] < 300 or any(
                f in titulo.lower() or f in encabezados for f in frases_construccion
            )
        else:
            detalle["en_construccion"] = False
        detalle["dominio_parkeado"] = any(m in html_bajo for m in MARCAS_DOMINIO_PARKEADO)
        detalle["hosting_gratuito"] = es_hosting_gratuito(str(r.url))
        detalle["tienda_cerrada"] = any(f in texto_bajo for f in FRASES_TIENDA_CERRADA) or (
            # Shopify sends every visitor of a store that is not open to /password.
            urlparse(url_final).path.rstrip("/").endswith("/password")
        )

        # --- Señales de antigüedad ---
        #
        # Van sobre el MISMO html que ya se bajó: no cuestan una request más.
        # Es lo que separa una web de 2011 que técnicamente anda bien —el
        # cliente del producto de remodelación— de una moderna. Ver
        # `antiguedad.py`, incluido por qué el umbral no está calibrado.
        detalle.update(senales_de_antiguedad(sopa, html, texto_plano))

        # Little text means a thin page only when the text is all there is. A
        # page built with JavaScript arrives empty and fills itself in the
        # browser; measured on the real base, those were half of the sites
        # reported as "minimal content", including brand new ones.
        detalle["armada_con_js"] = _armada_con_js(sopa, html_bajo, detalle.get("generador"))
        detalle["contenido_minimo"] = len(texto_plano) < 300 and not detalle["armada_con_js"]

        # --- Contacto ---
        self._extraer_contacto(sopa, html, texto_plano, salida, pais)

        # Si la home no dio teléfono o no dio mail, vale una segunda request a
        # la página de contacto: es donde suelen estar los datos de verdad.
        sin_telefono = not salida["telefono_whatsapp"] and not salida["telefonos_html"]
        if sin_telefono or not salida["emails"]:
            if url_contacto := self._buscar_pagina_contacto(sopa, str(r.url)):
                detalle["visito_pagina_contacto"] = url_contacto
                await self._raspar_pagina_contacto(url_contacto, salida, pais)

        detalle["tiene_whatsapp_en_web"] = salida["telefono_whatsapp"] is not None
        detalle["redes_en_web"] = list(salida["redes"])
        detalle["emails_en_web"] = salida["emails"]
        # The one the lead keeps: the first found, `mailto:` links before text.
        detalle["email_web"] = salida["emails"][0] if salida["emails"] else None
        return salida

    def _extraer_contacto(
        self, sopa: BeautifulSoup, html: str, texto_plano: str, salida: dict, pais: str
    ) -> None:
        """Junta teléfonos, WhatsApp y redes de una página ya descargada."""
        for a in sopa.find_all("a", href=True):
            href = a["href"].strip()
            if href.startswith("tel:"):
                salida["telefonos_html"].append(href[4:])
                continue
            tipo, limpia = clasificar_url(href)
            if tipo == "whatsapp":
                if numero := numero_desde_link_whatsapp(limpia, pais):
                    salida["telefono_whatsapp"] = salida["telefono_whatsapp"] or numero
            elif tipo and tipo != "web":
                salida["redes"].setdefault(tipo, limpia)

        # Barrido del HTML crudo: agarra los wa.me escondidos en JS y JSON-LD.
        if not salida["telefono_whatsapp"]:
            for crudo in PATRON_WHATSAPP.findall(html):
                numero = numero_desde_link_whatsapp(f"wa.me/{crudo}", pais)
                if numero:
                    salida["telefono_whatsapp"] = numero
                    break

        if not salida["telefonos_html"]:
            salida["telefonos_html"] = extraer_telefonos_de_texto(texto_plano, pais)

        # Emails: `mailto:` links first (the owner chose to publish them), then
        # addresses written in the visible text.
        candidatos = [
            a["href"]
            for a in sopa.find_all("a", href=True)
            if a["href"].strip().lower().startswith("mailto:")
        ]
        candidatos += PATRON_EMAIL_EN_TEXTO.findall(texto_plano)
        for crudo in candidatos:
            email = normalizar_email(crudo)
            if (
                email
                and es_email_util(email)
                and not email.endswith(EXTENSIONES_DE_ARCHIVO)
                and email not in salida["emails"]
            ):
                salida["emails"].append(email)

    @staticmethod
    def _buscar_pagina_contacto(sopa: BeautifulSoup, url_base: str) -> str | None:
        for a in sopa.find_all("a", href=True):
            texto = a.get_text(" ", strip=True).lower()
            href = a["href"].lower()
            if any(p in texto or p in href for p in PALABRAS_CONTACTO):
                destino = urljoin(url_base, a["href"])
                if destino.startswith(("http://", "https://")) and destino != url_base:
                    return destino
        return None

    async def _raspar_pagina_contacto(self, url: str, salida: dict, pais: str) -> None:
        try:
            try:
                r = await self._cliente.get(url)
            except Exception as e:  # noqa: BLE001 - mismo certificado roto de la home
                if not _es_error_de_certificado(e):
                    raise
                r = await self._cliente_inseguro.get(url)
            if r.status_code >= 400:
                return
            sopa = BeautifulSoup(r.text, "lxml")
            self._extraer_contacto(sopa, r.text, sopa.get_text(" ", strip=True), salida, pais)
        except Exception as e:  # noqa: BLE001 - la página de contacto es opcional
            log.debug("No se pudo leer la página de contacto %s: %s", url, e)

    @staticmethod
    def _diagnosticar(detalle: dict) -> Diagnostico:
        if not detalle.get("tiene_web") or detalle.get("plataforma_ajena"):
            return Diagnostico.SIN_WEB
        if not detalle.get("responde"):
            return Diagnostico.WEB_CAIDA
        # Alive but unreadable: nothing measurable to sell, so it is kept like
        # a sound website instead of being reported as down.
        if detalle.get("bloqueo_anti_bot"):
            return Diagnostico.WEB_OK
        if detalle.get("status", 200) >= 400:
            return Diagnostico.WEB_CAIDA
        # Un dominio parkeado, "en construcción" o una tienda dada de baja es, a
        # los fines comerciales, exactamente lo mismo que no tener web.
        if (
            detalle.get("dominio_parkeado")
            or detalle.get("en_construccion")
            or detalle.get("tienda_cerrada")
        ):
            return Diagnostico.SIN_WEB

        problemas = [
            detalle.get("sin_viewport"),  # no anda bien en celular
            not detalle.get("https"),  # sin candado: Chrome la marca insegura
            # Peor que no tener HTTPS: tenerlo roto. Chrome interpone una
            # pantalla de advertencia que hay que saltear a propósito.
            detalle.get("cert_invalido"),
            detalle.get("lenta"),
            detalle.get("contenido_minimo"),
            detalle.get("sin_titulo"),
        ]
        if any(problemas):
            # Lo técnico gana siempre, y no por prolijidad: un certificado
            # vencido o una web que no anda en el celular es un problema que el
            # dueño puede comprobar solo en dos segundos, mientras que "está
            # vieja" es un argumento discutible. Si hay las dos cosas, se vende
            # la que no se discute.
            return Diagnostico.WEB_DEFICIENTE
        # Acá llega lo que hasta ahora salía WEB_OK y se daba por perdido.
        if es_web_vieja(detalle):
            return Diagnostico.WEB_VIEJA
        return Diagnostico.WEB_OK


# Los motivos técnicos se guardan crudos en el diagnóstico (sirven para depurar),
# but they are translated for people: a "(timeout)" or an
# "(SSLCertVerificationError)" means nothing to a business owner.
MOTIVOS_EN_CRIOLLO = {
    "timeout": "tarda tanto que el navegador se rinde",
    "ConnectError": "el servidor no responde",
    "ConnectTimeout": "el servidor no responde",
    "ReadTimeout": "se queda colgado a mitad de camino",
    "SSLError": "tiene el certificado de seguridad roto",
    "SSLCertVerificationError": "tiene el certificado de seguridad vencido",
    "RemoteProtocolError": "el servidor contesta cualquier cosa",
    "TooManyRedirects": "queda dando vueltas entre redirecciones",
    "UnsupportedProtocol": "la dirección está mal cargada",
}


def redes_verificadas_de(detalle: dict) -> dict[str, str]:
    """Las redes verificables de un lead, sacadas del detalle guardado.

    Los leads auditados antes de que existiera `redes_verificadas` se filtran
    al vuelo, así no hace falta migrar la columna.
    """
    verificadas = detalle.get("redes_verificadas")
    if isinstance(verificadas, dict):
        return verificadas
    redes = detalle.get("redes")
    if not isinstance(redes, dict):
        return {}
    return filtrar_redes_verificables(redes)


def resumir_problemas(detalle: dict) -> list[str]:
    """Traduce el detalle técnico a frases que un dueño de negocio entiende.

    `leadhunter ver` shows these instead of the raw JSON.
    """
    problemas: list[str] = []
    if not detalle.get("tiene_web"):
        return problemas
    if not detalle.get("responde"):
        motivo = detalle.get("motivo", "")
        explicacion = MOTIVOS_EN_CRIOLLO.get(motivo)
        problemas.append(f"el sitio no abre: {explicacion}" if explicacion else "el sitio no abre")
        return problemas
    if (status := detalle.get("status", 200)) >= 400:
        problemas.append(f"el sitio devuelve un error {status}")
        return problemas
    if detalle.get("dominio_parkeado"):
        problemas.append("el dominio está parkeado, no hay sitio real")
    if detalle.get("en_construccion"):
        problemas.append("el sitio dice que está en construcción")
    if detalle.get("cert_invalido"):
        problemas.append(
            f"{detalle.get('cert_motivo', 'el certificado no es válido')}, "
            "así que Chrome muestra una pantalla roja de advertencia antes de dejar entrar"
        )
    if detalle.get("sin_viewport"):
        problemas.append("el sitio no está adaptado para celulares")
    if not detalle.get("https") and not detalle.get("cert_invalido"):
        problemas.append("el sitio no tiene HTTPS y el navegador lo marca como no seguro")
    if detalle.get("lenta"):
        problemas.append(f"el sitio tarda {detalle.get('segundos_carga')} segundos en cargar")
    if detalle.get("contenido_minimo"):
        problemas.append("el sitio casi no tiene contenido")
    if detalle.get("sin_titulo"):
        problemas.append("el sitio no tiene título, así que en Google aparece mal")
    elif detalle.get("sin_descripcion"):
        problemas.append("el sitio no tiene descripción para los resultados de Google")
    return problemas
