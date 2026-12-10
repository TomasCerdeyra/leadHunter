"""Quién puede entrar al panel.

Mientras el panel escucha en 127.0.0.1 no hace falta contraseña: para llegarle
hay que estar ya adentro de la computadora. Eso cambia en el momento en que se
lo abre para verlo desde el celular — ahí cualquiera en la misma red llega, y el
panel prende y apaga el agente, edita objetivos y corre acciones sobre la base.

Por eso `crear_app` se niega a arrancar escuchando fuera de localhost si no hay
`PANEL_PASSWORD` en el `.env`. Es preferible un error claro al arrancar que un
panel abierto sin que nadie se entere.

Se usa HTTP Basic porque el navegador ya lo sabe hacer: no hay pantalla de login
que mantener y en el celular funciona igual. Basic manda las credenciales
codificadas pero NO cifradas, así que la recomendación es llegar por Tailscale
(que cifra todo el túnel) y no abriendo un puerto del router.
"""

import secrets

from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware

from ..config import Config
from ..logging_setup import get_logger

log = get_logger(__name__)

HOSTS_LOCALES = {"127.0.0.1", "localhost", "::1"}


class ErrorDeSeguridad(RuntimeError):
    """El panel está configurado de una forma que lo dejaría abierto."""


def verificar_configuracion(c: Config) -> None:
    """Corta el arranque si el panel quedaría expuesto sin contraseña."""
    if c.panel_host in HOSTS_LOCALES or c.panel_password:
        return
    raise ErrorDeSeguridad(
        f"El panel está configurado para escuchar en {c.panel_host}, que lo deja "
        "accesible desde otras máquinas, y no tiene contraseña.\n"
        "Poné PANEL_PASSWORD en el .env, o dejá PANEL_HOST=127.0.0.1 para que "
        "sólo se vea desde esta computadora."
    )


class AutenticacionBasica(BaseHTTPMiddleware):
    """Pide usuario y contraseña si hay una configurada."""

    def __init__(self, app, usuario: str, password: str) -> None:
        super().__init__(app)
        self._usuario = usuario
        self._password = password

    async def dispatch(self, request: Request, call_next):
        cabecera = request.headers.get("authorization", "")
        if not self._valida(cabecera):
            # Sin WWW-Authenticate el navegador no muestra el cuadro de login.
            return _pedir_credenciales()
        return await call_next(request)

    def _valida(self, cabecera: str) -> bool:
        import base64

        if not cabecera.lower().startswith("basic "):
            return False
        try:
            crudo = base64.b64decode(cabecera[6:]).decode("utf-8")
            usuario, _, password = crudo.partition(":")
        except Exception:  # noqa: BLE001 - cabecera mal formada
            return False
        # compare_digest y no ==: comparar de a un carácter filtra por el tiempo
        # que tarda en fallar cuántos caracteres del principio acertaste.
        return secrets.compare_digest(usuario, self._usuario) and secrets.compare_digest(
            password, self._password
        )


def _pedir_credenciales():
    from starlette.responses import Response

    return Response(
        status_code=401,
        content="Panel de LeadHunter",
        headers={"WWW-Authenticate": 'Basic realm="LeadHunter"'},
    )


__all__ = [
    "AutenticacionBasica",
    "ErrorDeSeguridad",
    "HTTPException",
    "verificar_configuracion",
]
