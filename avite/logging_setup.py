"""Application (diagnostic) logging to data/logs/avite.log.

Separate from the audit log: this file holds tracebacks and diagnostics for
debugging; the audit log is the record of user-visible actions.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from avite.config import Settings

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def configure_logging(settings: Settings) -> None:
    root = logging.getLogger("avite")
    if any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        return
    settings.ensure_dirs()
    handler = RotatingFileHandler(
        settings.log_dir / "avite.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter(_FORMAT))
    root.addHandler(handler)
    root.setLevel(settings.log_level)
    root.propagate = False
