"""Pluggable log sinks (adapters). A sink is a factory returning a `logging.Handler`.

Built in: "otlp" (OpenTelemetry logs over OTLP/HTTP -> Grafana, Datadog, Honeycomb, an OTel collector, ...).
Register more with `register_sink("name", factory)`; enable via `logging.sinks` in config.py.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from miva_config import Settings

SinkFactory = Callable[[Settings, str], logging.Handler]
_SINKS: dict[str, SinkFactory] = {}


def register_sink(name: str, factory: SinkFactory) -> None:
    _SINKS[name] = factory


def build_sink(name: str, cfg: Settings, service: str) -> logging.Handler:
    try:
        return _SINKS[name](cfg, service)
    except KeyError:
        raise ValueError(f"unknown log sink '{name}'. Known: {sorted(_SINKS)}") from None


def _otlp_sink(cfg: Settings, service: str) -> logging.Handler:
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.resources import Resource

    provider = LoggerProvider(resource=Resource.create({"service.name": f"miva-{service}"}))
    provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(endpoint=f"{cfg.tracing.otlp_endpoint.rstrip('/')}/v1/logs"))
    )
    return LoggingHandler(logger_provider=provider)


register_sink("otlp", _otlp_sink)
