"""Eval of the `sre_console` prompt (miva_voice/prompts/sre_console.md) on golden/sre_agent.jsonl.

See console_harness.py for how the agent runs, what is checked and the metrics.
"""

from __future__ import annotations

from miva_config import Settings

from .common import Mode, Report
from .console_harness import evaluate_prompt

NAME = "sre_console"


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    return await evaluate_prompt(NAME, "sre_console", "sre_agent", mode, cfg)
