from __future__ import annotations

import logging
import os
import time
from logging.handlers import RotatingFileHandler


class _UTCFormatter(logging.Formatter):
    converter = time.gmtime


def configure_logging(level: str = "INFO", log_file: str | None = None, max_bytes: int = 1_000_000, backups: int = 3) -> None:
    formatter = _UTCFormatter("%(asctime)sZ %(levelname)s %(name)s: %(message)s")
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        root.addHandler(handler)
        if log_file:
            directory = os.path.dirname(log_file) or "."
            os.makedirs(directory, exist_ok=True)
            file_handler = RotatingFileHandler(log_file, maxBytes=max_bytes, backupCount=backups)
            file_handler.setFormatter(formatter)
            root.addHandler(file_handler)
