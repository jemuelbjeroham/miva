"""Eval of the `operator_console` prompt (miva_voice/prompts/operator_console.md) on golden/operator_agent.jsonl.

See console_harness.py for how the agent runs, what is checked and the metrics.
"""

from __future__ import annotations

from miva_config import Settings

from .common import Mode, Report
from .console_harness import evaluate_prompt

NAME = "operator_console"


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    return await evaluate_prompt(NAME, "operator_console", "operator_agent", mode, cfg)
