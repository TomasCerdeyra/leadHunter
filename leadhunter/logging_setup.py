"""Logging único para todo el proyecto: lindo en consola, plano en archivo.

El archivo importa porque el orquestador puede correr desatendido como
servicio en segundo plano, y ahí la consola no la ve nadie.
"""

import logging
from logging.handlers import RotatingFileHandler

from rich.logging import RichHandler

from .config import RAIZ

_configurado = False


def configurar_logging(nivel: int = logging.INFO) -> None:
    global _configurado
    if _configurado:
        return

    dir_logs = RAIZ / "logs"
    dir_logs.mkdir(exist_ok=True)

    consola = RichHandler(rich_tracebacks=True, show_path=False, log_time_format="%H:%M:%S")
    consola.setFormatter(logging.Formatter("%(message)s"))

    archivo = RotatingFileHandler(
        dir_logs / "leadhunter.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    archivo.setFormatter(logging.Formatter("%(asctime)s %(levelname)-8s %(name)-28s %(message)s"))

    logging.basicConfig(level=nivel, handlers=[consola, archivo], force=True)

    # Estas librerías loguean cada request y tapan todo lo demás.
    for ruidosa in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(ruidosa).setLevel(logging.WARNING)

    _configurado = True


def get_logger(nombre: str) -> logging.Logger:
    configurar_logging()
    return logging.getLogger(nombre)
