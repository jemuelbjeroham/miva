"""Root logging setup. Non-blocking: the app only enqueues records; a listener thread formats and writes them,
so file I/O and network sinks never stall the audio / asyncio loops."""

from __future__ import annotations

import logging
import queue
import sys
from dataclasses import dataclass, field
from logging.handlers import QueueHandler, QueueListener

from miva_config import Settings, settings

from .formatters import ConsoleFormatter, ContextFilter, JsonFormatter
from .handlers import rotating_file_handler
from .sinks import build_sink

_NOISY = ("httpx", "httpcore", "websockets", "urllib3", "google_genai", "asyncio", "PIL")


@dataclass
class LoggingHandle:
    listener: QueueListener
    handlers: list[logging.Handler] = field(default_factory=list)

    def stop(self) -> None:
        self.listener.stop()
        for h in self.handlers:
            h.close()
        root = logging.getLogger()
        for h in list(root.handlers):
            if isinstance(h, QueueHandler):
                root.removeHandler(h)


def configure_logging(service: str, cfg: Settings | None = None) -> LoggingHandle:
    cfg = cfg or settings()
    lc = cfg.logging
    json_fmt = JsonFormatter()

    handlers: list[logging.Handler] = []
    if lc.to_console:
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(json_fmt if lc.json_format else ConsoleFormatter())
        handlers.append(console)
    if lc.to_file:
        fh = rotating_file_handler(lc, service)
        fh.setFormatter(json_fmt)  # files are always JSON lines
        handlers.append(fh)
    handlers += [build_sink(name, cfg, service) for name in lc.sinks]

    q: queue.Queue[logging.LogRecord] = queue.Queue(maxsize=10_000)
    qh = _DropWhenFullQueueHandler(q)
    qh.addFilter(ContextFilter(service))

    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(qh)
    root.setLevel(lc.level.upper())
    for name in _NOISY:
        logging.getLogger(name).setLevel(logging.WARNING)

    listener = QueueListener(q, *handlers, respect_handler_level=True)
    listener.start()
    return LoggingHandle(listener, handlers)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


class _DropWhenFullQueueHandler(QueueHandler):
    """Never block a hot path on logging: if the queue is full, drop and count."""

    dropped = 0

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        # Format message + args now (thread-safe snapshot) but keep the record's extra fields intact.
        record.msg = record.getMessage()
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        return record

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            type(self).dropped += 1
