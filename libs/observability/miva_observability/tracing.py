"""OpenTelemetry tracing with pluggable exporters (adapters).

Built in: "console", "otlp" (any OTLP/HTTP backend), "langfuse" (Langfuse's OTLP endpoint, basic auth from
LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY). Register more with `register_exporter("name", factory)`.
"""

from __future__ import annotations

import base64
import functools
import inspect
from collections.abc import Callable
from typing import Any

from miva_config import Settings, settings
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

ExporterFactory = Callable[[Settings], SpanExporter]
_EXPORTERS: dict[str, ExporterFactory] = {}


def register_exporter(name: str, factory: ExporterFactory) -> None:
    _EXPORTERS[name] = factory


def build_exporter(name: str, cfg: Settings) -> SpanExporter:
    try:
        return _EXPORTERS[name](cfg)
    except KeyError:
        raise ValueError(f"unknown trace exporter '{name}'. Known: {sorted(_EXPORTERS)}") from None


def langfuse_headers(cfg: Settings) -> dict[str, str]:
    if not (cfg.langfuse_public_key and cfg.langfuse_secret_key):
        raise ValueError("langfuse exporter needs LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY in .env")
    raw = f"{cfg.langfuse_public_key.get_secret_value()}:{cfg.langfuse_secret_key.get_secret_value()}"
    return {"Authorization": "Basic " + base64.b64encode(raw.encode()).decode()}


def _otlp(cfg: Settings) -> SpanExporter:
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    return OTLPSpanExporter(endpoint=f"{cfg.tracing.otlp_endpoint.rstrip('/')}/v1/traces")


def _langfuse(cfg: Settings) -> SpanExporter:
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    host = cfg.tracing.langfuse_host.rstrip("/")
    return OTLPSpanExporter(endpoint=f"{host}/api/public/otel/v1/traces", headers=langfuse_headers(cfg))


register_exporter("console", lambda _cfg: ConsoleSpanExporter())
register_exporter("otlp", _otlp)
register_exporter("langfuse", _langfuse)


def configure_tracing(service: str, cfg: Settings | None = None) -> TracerProvider:
    cfg = cfg or settings()
    provider = TracerProvider(
        resource=Resource.create({"service.name": f"miva-{service}", "service.namespace": "miva"}),
        sampler=ParentBased(TraceIdRatioBased(cfg.tracing.sample_ratio)),
    )
    for name in cfg.tracing.exporters:
        exporter = build_exporter(name, cfg)
        processor: SpanProcessor = SimpleSpanProcessor(exporter) if name == "console" else BatchSpanProcessor(exporter)
        provider.add_span_processor(processor)
    return provider


def get_tracer(name: str) -> trace.Tracer:
    return trace.get_tracer(name)


def traced(name: str | None = None, **attrs: Any) -> Callable:
    """Decorator: wrap a sync or async function in a span."""

    def deco(fn: Callable) -> Callable:
        span_name = name or f"{fn.__module__}.{fn.__qualname__}"
        tracer = get_tracer(fn.__module__)
        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def aw(*a: Any, **kw: Any) -> Any:
                with tracer.start_as_current_span(span_name, attributes=attrs):
                    return await fn(*a, **kw)

            return aw

        @functools.wraps(fn)
        def w(*a: Any, **kw: Any) -> Any:
            with tracer.start_as_current_span(span_name, attributes=attrs):
                return fn(*a, **kw)

        return w

    return deco
