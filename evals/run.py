"""Evaluate MIVA's AI components one at a time against golden data.

    uv run python -m evals.run                              # every component, offline (free, no network)
    uv run python -m evals.run --component severity --mode live
    uv run python -m evals.run --list
    uv run python -m evals.run --mode live --case sev-feed-loss-on-air --case mm-sev1-feed-loss   # spot check
    uv run python -m evals.run --prompt sre_chat --mode live   # every eval that covers this prompt file

Writes one JSON report per component to .miva/evals/ and exits 1 if any metric misses evals/thresholds.yaml.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import logging
import sys

from miva_config import settings

from .components import common
from .components.common import LiveUnavailable, Report, offline_cfg

COMPONENTS = [
    "detector",
    "severity",
    "meeting_manager",
    "troubleshooting_agent",
    "rule_editor",
    "summarizer",
    "ticket_matcher",
    "compaction_agent",
    "handoff_router",
    "executor_agent",
    "severity_fallback",
    "sre_chat",
    "sre_console",
    "operator_chat",
    "operator_console",
    "bridge_voice",
    "screen_reader",
    "ingestion",
    "retrieval",
    "duplicate_check",
]

# Components whose golden data lives in a shared file (the rest use evals/golden/<component>.jsonl).
GOLDEN = {
    "severity_fallback": "severity",
    "sre_chat": "sre_agent",
    "sre_console": "sre_agent",
    "operator_chat": "operator_agent",
    "operator_console": "operator_agent",
}

# Every prompt file -> the component evals that exercise it (`--prompt <name>`). tests/test_component_evals.py fails
# when a prompt file is added without an entry here (or in NOT_EVALUATED, with the reason).
PROMPTS = {
    # apps/backend/miva_backend/agents/prompts
    "compaction_agent": ["compaction_agent"],
    "executor": ["executor_agent"],
    "executor_check": ["executor_agent"],
    "meeting_manager": ["meeting_manager"],
    "rule_editor": ["rule_editor"],
    "severity_fallback": ["severity_fallback", "severity"],
    "summarizer": ["summarizer"],
    "troubleshooting_agent": ["troubleshooting_agent"],
    # apps/voice-agent/miva_voice/prompts
    "sre_chat": ["sre_chat"],
    "sre_console": ["sre_console"],
    "operator_chat": ["operator_chat"],
    "operator_console": ["operator_console"],
    "voice": ["bridge_voice"],
    "screen_text": ["screen_reader"],
    # apps/ingestion/miva_ingestion/prompts
    "image_description": ["ingestion"],
}
# Prompt files with no component eval yet, and why (kept visible so the gap is not forgotten).
NOT_EVALUATED = {
    "scribe": "the scribe agent is not built yet (agents/scribe_agent.py is a stub)",
    "diarize": "post-call transcription needs recorded multi-speaker audio fixtures (voice evals: live suite TODO)",
    "phone_call": "miva-wss's live call agent is off (phone_audio.agent = sample); golden cases (AI disclosure, no "
    "tools, untrusted caller speech, silence on recorded menus) come before it is switched on",
}


async def run(components: list[str], mode: str) -> list[Report]:
    cfg = offline_cfg() if mode == "offline" else settings()
    reports = []
    for name in components:
        module = importlib.import_module(f"evals.components.{name}")
        report = await module.evaluate(mode, cfg)
        if not report.cases:  # --case filtered this component out entirely
            continue
        report.apply_thresholds()
        path = report.write()
        print(report.summary())
        print(f"  report: {path}\n")
        reports.append(report)
    return reports


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--component", default="all", choices=["all", *COMPONENTS])
    ap.add_argument("--mode", default="offline", choices=["offline", "live"])
    ap.add_argument("--prompt", choices=sorted(PROMPTS), help="run every component eval that covers this prompt")
    ap.add_argument("--list", action="store_true", help="list components and exit")
    ap.add_argument(
        "--case", action="append", default=[], help="run only this golden case id (repeatable; keeps live runs cheap)"
    )
    ap.add_argument("-v", "--verbose", action="store_true", help="show component logs")
    args = ap.parse_args(argv)
    if args.list:
        print("\n".join(COMPONENTS))
        return 0
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.ERROR, format="%(levelname)s %(name)s %(message)s"
    )
    if args.prompt:
        components = PROMPTS[args.prompt]
    else:
        components = COMPONENTS if args.component == "all" else [args.component]
    common.ONLY_CASES = set(args.case) or None
    try:
        reports = asyncio.run(run(components, args.mode))
    except LiveUnavailable as e:
        print(f"cannot run live: {e}", file=sys.stderr)
        return 2
    failed = [r.component for r in reports if not r.passed]
    print("ALL PASSED" if not failed else f"FAILED: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
