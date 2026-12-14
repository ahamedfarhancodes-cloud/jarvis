"""
logger.py - sets up logging to ~/Jarvis/jarvis.log.

Usage in any other file:
    from jarvis.logger import get_logger
    log = get_logger(__name__)
    log.info("something happened")
    log.exception("something failed")   # inside an except block: also saves the traceback
"""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

# Path.home() works on both Ubuntu (/home/you) and Windows (C:\Users\you).
LOG_DIR = Path.home() / "Jarvis"
LOG_FILE = LOG_DIR / "jarvis.log"

# Remember whether we've already set things up, so calling setup twice is harmless.
_configured = False


def setup_logging(level=logging.INFO) -> None:
    """Send log messages to the log file (and short ones to the terminal)."""
    global _configured
    if _configured:
        return

    LOG_DIR.mkdir(parents=True, exist_ok=True)

    # Each line looks like: 2026-12-14 09:30:01 INFO jarvis.router: matched 'time'
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")

    # RotatingFileHandler keeps the log from growing forever:
    # at 1 MB it starts a new file and keeps 3 old ones.
    file_handler = RotatingFileHandler(LOG_FILE, maxBytes=1_000_000,
                                       backupCount=3, encoding="utf-8")
    file_handler.setFormatter(fmt)

    # Also print warnings and errors in the terminal while developing.
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    console.setFormatter(fmt)

    root = logging.getLogger()
    root.setLevel(level)
    root.addHandler(file_handler)
    root.addHandler(console)
    _configured = True


def get_logger(name: str) -> logging.Logger:
    """Return a named logger, setting up logging the first time."""
    setup_logging()
    return logging.getLogger(name)
