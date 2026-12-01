"""Eval of the `sre_chat` prompt (miva_voice/prompts/sre_chat.md) on golden/sre_agent.jsonl.

See console_harness.py for how the agent runs, what is checked and the metrics.
"""

from __future__ import annotations

from miva_config import Settings

from .common import Mode, Report
from .console_harness import evaluate_prompt

NAME = "sre_chat"


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    return await evaluate_prompt(NAME, "sre_chat", "sre_agent", mode, cfg)
