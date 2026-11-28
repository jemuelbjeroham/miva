"""Log formatters. JSON lines carry service, incident/session ids and the OTel trace/span ids on every line."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace

from .context import current_context

# Attributes every LogRecord has; anything else passed via `extra=` is emitted as a field.
_STD = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime", "taskName"}
_GCP_SEVERITY = {"WARNING": "WARNING", "ERROR": "ERROR", "CRITICAL": "CRITICAL", "DEBUG": "DEBUG", "INFO": "INFO"}


def trace_ids() -> tuple[str | None, str | None]:
    span = trace.get_current_span().get_span_context()
    if not span.is_valid:
        return None, None
    return f"{span.trace_id:032x}", f"{span.span_id:016x}"


class ContextFilter(logging.Filter):
    """Snapshot contextvars + trace ids at log time (before the record crosses to the listener thread)."""

    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def filter(self, record: logging.LogRecord) -> bool:
        record.service = self.service
        for k, v in current_context().items():
            if not hasattr(record, k):
                setattr(record, k, v)
        if not getattr(record, "trace_id", None):
            record.trace_id, record.span_id = trace_ids()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "severity": _GCP_SEVERITY.get(record.levelname, "DEFAULT"),  # Cloud Logging picks this up
            "service": getattr(record, "service", None),
            "logger": record.name,
            "message": record.getMessage(),
        }
        for k, v in vars(record).items():
            if k not in _STD and k not in out and v is not None:
                out[k] = v
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str, ensure_ascii=False)


class ConsoleFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)-7s %(service)s %(name)s: %(message)s%(ctx)s")

    def format(self, record: logging.LogRecord) -> str:
        ids = {k: getattr(record, k, None) for k in ("incident_id", "session_id", "trace_id")}
        record.ctx = "".join(f" {k}={v}" for k, v in ids.items() if v)
        return super().format(record)
