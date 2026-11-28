import gzip
import json
import logging

import pytest
from miva_config import Settings
from miva_config.config import LoggingSettings, TracingSettings
from miva_observability import bind_context, configure_logging, get_tracer, setup_observability
from miva_observability.tracing import build_exporter, configure_tracing, langfuse_headers
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


def _cfg(tmp_path, **lg) -> Settings:
    return Settings(_env_file=None, logging=LoggingSettings(dir=tmp_path, to_console=False, **lg))


def _lines(path):
    return [json.loads(x) for x in path.read_text().splitlines() if x]


def test_json_lines_carry_service_and_context(tmp_path):
    h = configure_logging("svc", _cfg(tmp_path))
    with bind_context(incident_id="INC-1", session_id="S-1"):
        logging.getLogger("t").info("hello %s", "world", extra={"meet_url": "https://meet.example/x"})
    h.stop()
    [rec] = [r for r in _lines(tmp_path / "svc" / "svc.log") if r["logger"] == "t"]
    assert rec["message"] == "hello world"
    assert rec["service"] == "svc" and rec["incident_id"] == "INC-1" and rec["session_id"] == "S-1"
    assert rec["meet_url"] == "https://meet.example/x" and rec["severity"] == "INFO"


def test_context_does_not_leak_after_block(tmp_path):
    h = configure_logging("svc", _cfg(tmp_path))
    with bind_context(incident_id="INC-1"):
        pass
    logging.getLogger("t").info("after")
    h.stop()
    [rec] = [r for r in _lines(tmp_path / "svc" / "svc.log") if r["logger"] == "t"]
    assert "incident_id" not in rec


def test_size_rotation_gzips_old_files(tmp_path):
    h = configure_logging("svc", _cfg(tmp_path, max_bytes=2_000, backup_count=3))
    for i in range(200):
        logging.getLogger("t").info("line %d %s", i, "x" * 50)
    h.stop()
    rotated = sorted((tmp_path / "svc").glob("svc.log.*.gz"))
    assert 1 <= len(rotated) <= 3
    assert gzip.decompress(rotated[0].read_bytes()).startswith(b"{")


def test_trace_ids_are_stamped_on_logs(tmp_path):
    exporter = InMemorySpanExporter()
    cfg = _cfg(tmp_path)
    obs = setup_observability("svc", cfg, set_global_tracer=False).start()
    obs.tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = obs.tracer_provider.get_tracer("t")
    with tracer.start_as_current_span("turn"):
        logging.getLogger("t").info("inside span")
    obs.stop()
    [rec] = [r for r in _lines(tmp_path / "svc" / "svc.log") if r.get("message") == "inside span"]
    assert len(rec["trace_id"]) == 32 and exporter.get_finished_spans()[0].name == "turn"


def test_langfuse_exporter_needs_keys():
    with pytest.raises(ValueError, match="LANGFUSE_PUBLIC_KEY"):
        build_exporter("langfuse", Settings(_env_file=None, tracing=TracingSettings(exporters=["langfuse"])))


def test_langfuse_basic_auth_header():
    cfg = Settings(_env_file=None, langfuse_public_key="pk-lf-1", langfuse_secret_key="sk-lf-2")
    assert langfuse_headers(cfg) == {"Authorization": "Basic cGstbGYtMTpzay1sZi0y"}


def test_unknown_exporter_is_an_error():
    with pytest.raises(ValueError, match="unknown trace exporter"):
        configure_tracing("svc", Settings(_env_file=None, tracing=TracingSettings(exporters=["nope"])))


def test_no_exporters_is_a_noop_provider():
    provider = configure_tracing("svc", Settings(_env_file=None))
    with provider.get_tracer("t").start_as_current_span("x"):
        pass
    provider.shutdown()
    assert get_tracer("t") is not None
