"""Lightweight rotating file logging and uncaught exception hooks for Otoshiori."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import sys
import threading

from .models import DATA_DIR

_INITIALIZED = False


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure rotating file logging under `data/logs/otoshiori.log` and crash hooks."""
    global _INITIALIZED
    logger = logging.getLogger("otoshiori")
    if _INITIALIZED:
        return logger
    _INITIALIZED = True

    logger.setLevel(level)
    logger.propagate = False

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        log_dir = DATA_DIR / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            str(log_dir / "otoshiori.log"),
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
            delay=True,
        )
        handler.setFormatter(fmt)
        logger.addHandler(handler)
    except Exception:
        logger.addHandler(logging.NullHandler())

    orig_excepthook = sys.excepthook

    def _sys_excepthook(exc_type, exc_value, exc_tb) -> None:
        if not issubclass(exc_type, KeyboardInterrupt):
            logger.critical(
                "Uncaught exception",
                exc_info=(exc_type, exc_value, exc_tb),
            )
        try:
            orig_excepthook(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    sys.excepthook = _sys_excepthook

    if hasattr(threading, "excepthook"):
        orig_thread_hook = threading.excepthook

        def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
            if not issubclass(args.exc_type, SystemExit):
                logger.critical(
                    "Uncaught exception in thread %s",
                    getattr(args.thread, "name", "?"),
                    exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
                )
            try:
                orig_thread_hook(args)
            except Exception:
                pass

        threading.excepthook = _thread_excepthook

    return logger
