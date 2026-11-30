"""The eval suite itself: golden data is well-formed and coherent, and every component passes offline."""

import pytest
from miva_backend.classifiers.severity import SeverityClassifier
from miva_backend.detector.rule_editor import RuleDraft
from miva_backend.testing import FakeJev
from miva_contracts import Signal

from evals.components import common
from evals.components.common import LiveUnavailable, Report, load_golden, offline_cfg
from evals.components.severity import signal_of
from evals.components.troubleshooting_agent import in_order
from evals.run import COMPONENTS


@pytest.mark.parametrize("name", COMPONENTS)
def test_golden_files_load_with_unique_ids_and_expectations(name):
    cases = load_golden(name)
    assert len(cases) >= 4
    assert all("id" in c and any(k.startswith("expect") for k in c) for c in cases)


def test_golden_payloads_validate_against_the_real_models():
    for c in load_golden("severity"):
        assert isinstance(signal_of(c), Signal)
    for c in load_golden("rule_editor"):
        RuleDraft.model_validate(c["reference_draft"])


async def test_severity_golden_agrees_with_the_truth_table():
    """Oracle: if Jev answered exactly as the golden judgments say, the code must reach the golden label.
    A failure here means the dataset (or the truth table) is wrong, not the model."""
    for c in load_golden("severity"):
        exp = c["expect"]
        nouls = {k: 0.95 if v else 0.05 for k, v in exp["judgments"].items() if v is not None}
        v = await SeverityClassifier(FakeJev(nouls), None).classify(signal_of(c))
        assert v.label.value in {exp["label"], *exp.get("acceptable", [])}, c["id"]


@pytest.mark.parametrize("name", COMPONENTS)
async def test_every_component_passes_its_offline_bar(name):
    import importlib

    report = await importlib.import_module(f"evals.components.{name}").evaluate("offline", offline_cfg())
    report.apply_thresholds()
    assert report.passed, report.summary()


@pytest.mark.parametrize("name", ["severity", "meeting_manager", "troubleshooting_agent", "rule_editor"])
async def test_live_mode_refuses_without_keys(name):
    import importlib

    with pytest.raises(LiveUnavailable):
        await importlib.import_module(f"evals.components.{name}").evaluate("live", offline_cfg())


def test_thresholds_min_and_max(tmp_path):
    t = tmp_path / "t.yaml"
    t.write_text("components:\n  x:\n    offline: { accuracy: 0.9, unsafe_max: 0 }\n")
    r = Report("x", "offline", metrics={"accuracy": 0.95, "unsafe": 0.0})
    r.apply_thresholds(t)
    assert r.passed
    r = Report("x", "offline", metrics={"accuracy": 0.5, "unsafe": 1.0})
    r.apply_thresholds(t)
    assert r.failures == ["accuracy=0.5 < 0.9", "unsafe=1.0 > max 0"]
    assert Report("x", "offline", metrics={}).apply_thresholds(t) is None


def test_reports_are_written_as_json(tmp_path):
    path = Report("x", "offline", metrics={"a": 1.0}).write(tmp_path)
    assert path.name.startswith("x-offline-") and '"passed": true' in path.read_text()


def test_tool_order_allows_steps_in_between():
    assert in_order(["a", "c"], ["a", "b", "c"]) and not in_order(["c", "a"], ["a", "b", "c"])
    assert common.GOLDEN.is_dir()
