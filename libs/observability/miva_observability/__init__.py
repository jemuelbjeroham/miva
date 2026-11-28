"""MIVA observability: one call per service sets up logs + traces.

from miva_observability import setup_observability, get_logger, bind_context
async with setup_observability("voice-agent"):  # or the sync `setup_observability(...).start()`
    log = get_logger(__name__)
    with bind_context(incident_id="INC-1"):
        log.info("joined meet", extra={"meet_url": url})
"""

from .context import bind_context, current_context
from .logging_setup import LoggingHandle, configure_logging, get_logger
from .runtime import Observability, setup_observability
from .tracing import configure_tracing, get_tracer, traced

__all__ = [
    "LoggingHandle",
    "Observability",
    "bind_context",
    "configure_logging",
    "configure_tracing",
    "current_context",
    "get_logger",
    "get_tracer",
    "setup_observability",
    "traced",
]
