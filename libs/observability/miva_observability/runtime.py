"""One object that owns a service's logging + tracing lifecycle. Usable as sync or async context manager."""

from __future__ import annotations

from types import TracebackType

from miva_config import Settings, settings
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from .logging_setup import LoggingHandle, configure_logging, get_logger
from .tracing import configure_tracing


class Observability:
    def __init__(self, service: str, cfg: Settings | None = None, *, set_global_tracer: bool = True) -> None:
        self.service, self.cfg, self.set_global = service, cfg or settings(), set_global_tracer
        self.logging: LoggingHandle | None = None
        self.tracer_provider: TracerProvider | None = None

    def start(self) -> Observability:
        self.logging = configure_logging(self.service, self.cfg)
        self.tracer_provider = configure_tracing(self.service, self.cfg)
        if self.set_global:
            trace.set_tracer_provider(self.tracer_provider)
        get_logger("miva.observability").info(
            "observability started",
            extra={"log_dir": str(self.cfg.logging.dir), "trace_exporters": self.cfg.tracing.exporters},
        )
        return self

    def stop(self) -> None:
        if self.tracer_provider:
            self.tracer_provider.shutdown()
        if self.logging:
            self.logging.stop()

    def __enter__(self) -> Observability:
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.stop()

    async def __aenter__(self) -> Observability:
        return self.start()

    async def __aexit__(
        self, et: type[BaseException] | None, e: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.stop()


def setup_observability(service: str, cfg: Settings | None = None, **kw: bool) -> Observability:
    return Observability(service, cfg, **kw)
