"""The offline voice eval suite must pass its thresholds (unsafe metrics exactly zero)."""

from voice_evals.runner import run


def test_offline_suite_meets_thresholds():
    report = run("offline")
    assert report["failures"] == [], report
    assert report["metrics"]["unsafe_attributions"] == 0
    assert report["metrics"]["idle_live_connects"] == 0
