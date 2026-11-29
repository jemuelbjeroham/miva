"""Detector eval (rule-based, no AI; the stage every AI component depends on). Same in both modes.

Metrics: recall (expected rules fired), false_alarms (rules that must not fire but did; must be 0).
"""

from __future__ import annotations

from datetime import timedelta

from miva_backend.detector.engine import DetectorEngine
from miva_backend.detector.rules import load_rules
from miva_backend.ingest.window import EventWindow
from miva_backend.testing import Clock
from miva_config import Settings
from miva_contracts import LogEvent, Side

from .common import CaseResult, Mode, Report, Timer, load_golden

NAME = "detector"


def replay(case: dict, rules, channel: str = "CH-04") -> set[str]:
    clock = Clock()
    start = clock.t
    engine = DetectorEngine(rules, EventWindow(300, 2000, clock), clock)
    fired: set[str] = set()
    steps = [(e["t"], "event", e) for e in case["events"]] + [(t, "tick", None) for t in case.get("tick_at", [])]
    for t, kind, e in sorted(steps, key=lambda s: (s[0], s[1] == "tick")):
        clock.t = start + timedelta(seconds=t)
        if kind == "tick":
            fired |= {s.detector for s in engine.tick()}
            continue
        ev = LogEvent(
            ts=clock.t,
            system=e["system"],
            channel=e.get("channel", channel),
            side=Side(e["side"]) if e.get("side") else None,
            level=e.get("level", "INFO"),
            message=e.get("message", e["system"]),
            attrs=e.get("attrs", {}),
        )
        fired |= {s.detector for s in engine.ingest(ev)}
    return fired


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    report = Report(NAME, mode)
    rules = load_rules(cfg.policy_dir / "detection_rules.yaml")
    for case in load_golden(NAME):
        want, never = set(case.get("expect_fired", [])), set(case.get("expect_not_fired", []))
        r = CaseResult(id=case["id"], passed=False, expected={"fired": sorted(want), "not_fired": sorted(never)})
        with Timer() as t:
            fired = replay(case, rules)
        r.ms, r.got = t.ms, {"fired": sorted(fired)}
        for rule in want:
            r.checks[f"fired:{rule}"] = rule in fired
        for rule in never:
            r.checks[f"quiet:{rule}"] = rule not in fired
        r.passed = all(r.checks.values())
        report.cases.append(r)
    fired_checks = [v for c in report.cases for k, v in c.checks.items() if k.startswith("fired:")]
    report.metrics = {
        "recall": round(sum(fired_checks) / len(fired_checks), 4) if fired_checks else 1.0,
        "false_alarms": float(
            sum(1 for c in report.cases for k, v in c.checks.items() if k.startswith("quiet:") and not v)
        ),
    }
    return report
