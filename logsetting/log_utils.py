import logging
import os
import sys
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler

from config import get_settings

settings = get_settings()
os.makedirs(settings.LOG_DIR, exist_ok=True)

_LEVEL_NAME = (settings.LOG_LEVEL or "INFO").strip().upper()
_LEVEL = getattr(logging, _LEVEL_NAME, logging.INFO)

logger = logging.getLogger("dso_plan_logger")
logger.setLevel(_LEVEL)

formatter = logging.Formatter(
    "%(asctime)s - %(levelname)s - [%(filename)s:%(lineno)d] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


def _configure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if not callable(reconf):
            continue
        try:
            reconf(encoding="utf-8", errors="replace")
        except Exception:
            pass


if not logger.handlers:
    log_filename = os.path.join(
        settings.LOG_DIR,
        f"{settings.LOG_FILE_PREFIX}{datetime.now().strftime('%Y-%m-%d')}.log",
    )
    handler = TimedRotatingFileHandler(
        log_filename, when="midnight", interval=1, backupCount=7, encoding="utf-8"
    )
    handler.setLevel(_LEVEL)
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    if settings.LOG_TO_CONSOLE:
        _configure_stdio_utf8()
        console = logging.StreamHandler(stream=sys.stderr)
        console.setLevel(_LEVEL)
        console.setFormatter(formatter)
        logger.addHandler(console)


def log_info(message: str) -> None:
    logger.info(message, stacklevel=2)


def log_error(message: str) -> None:
    logger.error(message, stacklevel=2)


def log_warning(message: str) -> None:
    logger.warning(message, stacklevel=2)
