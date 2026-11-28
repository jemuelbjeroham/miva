"""File handlers with rotation + gzip of rotated files."""

from __future__ import annotations

import gzip
import logging
import os
import shutil
from logging.handlers import RotatingFileHandler, TimedRotatingFileHandler
from pathlib import Path

from miva_config.config import LoggingSettings


def _gzip_rotator(source: str, dest: str) -> None:
    with open(source, "rb") as src, gzip.open(dest, "wb") as dst:
        shutil.copyfileobj(src, dst)
    os.remove(source)


def _namer(name: str) -> str:
    return name + ".gz"


def rotating_file_handler(cfg: LoggingSettings, service: str) -> logging.Handler:
    path = Path(cfg.dir) / service / f"{service}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    if cfg.rotation == "time":
        handler: logging.handlers.BaseRotatingHandler = TimedRotatingFileHandler(
            path, when=cfg.when, backupCount=cfg.backup_count, encoding="utf-8", utc=True
        )
    else:
        handler = RotatingFileHandler(path, maxBytes=cfg.max_bytes, backupCount=cfg.backup_count, encoding="utf-8")
    handler.rotator = _gzip_rotator
    handler.namer = _namer
    return handler
