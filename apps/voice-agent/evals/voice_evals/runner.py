"""python -m voice_evals [--suite offline]  -> report JSON + exit code (1 if any threshold fails)."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import yaml
from miva_config.config import RUNTIME_DIR

from .suites import OFFLINE

THRESHOLDS = Path(__file__).resolve().parents[1] / "thresholds.yaml"


def run(suite: str = "offline") -> dict:
    if suite != "offline":
        raise SystemExit("only the offline suite exists yet; the live suite needs recorded WAV fixtures (TODO)")
    metrics: dict = {}
    for fn in OFFLINE:
        metrics |= fn()
    limits = yaml.safe_load(THRESHOLDS.read_text())[suite]
    failures = []
    for key, limit in limits.items():
        if key.endswith("_max"):
            name = key[: -len("_max")]
            if metrics[name] > limit:
                failures.append(f"{name}={metrics[name]:.3g} > {limit}")
        elif metrics[key] < limit:
            failures.append(f"{key}={metrics[key]:.3g} < {limit}")
    return {"suite": suite, "ts": datetime.now(UTC).isoformat(), "metrics": metrics, "failures": failures}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="voice_evals")
    ap.add_argument("--suite", default="offline")
    a = ap.parse_args(argv)
    report = run(a.suite)
    out = RUNTIME_DIR / "evals" / f"voice-{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str))
    for k, v in report["metrics"].items():
        if not k.startswith("_"):
            print(f"  {k:28s} {v:.3f}" if isinstance(v, float) else f"  {k:28s} {v}")
    print("PASS" if not report["failures"] else "FAIL: " + "; ".join(report["failures"]), f"-> {out}")
    return 1 if report["failures"] else 0
