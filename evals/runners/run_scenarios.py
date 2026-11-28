"""Runs scenarios in text mode against the simulator + agent (no audio), grades, checks thresholds.

TODO(day7):
1. For each scenario in the suite: reset simulator, inject fault, feed operator text, let agents run.
2. Collect: incident.severity, incident.fault_domain, owning_team, tool trajectory, audit log.
3. Grade with graders/*.py; write evals/reports/<timestamp>.json; exit 1 if below thresholds.yaml.
"""

import argparse
import sys
from pathlib import Path

import yaml


def load(suite: str) -> list[dict]:
    root = Path(__file__).resolve().parents[1] / "scenarios"
    items = [yaml.safe_load(p.read_text()) for p in sorted(root.glob("*.yaml"))]
    return [s for s in items if suite in s.get("suites", [])]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", default="smoke")
    args = ap.parse_args()
    scenarios = load(args.suite)
    print(f"{len(scenarios)} scenarios in suite '{args.suite}' (runner not implemented yet)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
