"""Eval of MIVA on a Meet bridge (prompt miva_voice/prompts/voice.md) on golden/bridge_voice.jsonl: the live
incident brief (plan + executor progress) in context, the meeting agent's real tools. See console_harness.py."""

from __future__ import annotations

from miva_config import Settings

from .common import Mode, Report
from .console_harness import evaluate_prompt

NAME = "bridge_voice"


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    return await evaluate_prompt(NAME, "voice", NAME, mode, cfg)
