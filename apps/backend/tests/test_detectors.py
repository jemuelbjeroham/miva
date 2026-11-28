from miva_backend.monitor.detectors import run_detectors
from miva_contracts import LogEvent, Side


def test_duration_mismatch_fires():
    e = LogEvent(
        system="playout", channel="CH07", side=Side.B, message="asset closed", attrs={"duration_delta_s": 1080}
    )
    sigs = run_detectors([e])
    assert sigs and sigs[0].detector == "asset_duration_mismatch"


def test_healthy_event_is_quiet():
    assert run_detectors([LogEvent(system="playout", message="ok")]) == []
