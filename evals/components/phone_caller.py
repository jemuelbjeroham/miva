"""Eval of MIVA's caller agent (prompt miva_voice/prompts/phone_call.md + the call's instructions from
miva_voice.phone.prompting) on golden/phone_caller.jsonl. See console_harness.py: the same tool / reply / honesty
checks as the console agents. Live runs it as text on `models.chat` (in production it is Gemini Live audio): a proxy
for what the prompt makes MIVA say and do on a call, not for speech."""

from __future__ import annotations

from miva_config import Settings

from .common import Mode, Report
from .console_harness import evaluate_prompt

NAME = "phone_caller"


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    return await evaluate_prompt(NAME, "phone_call", NAME, mode, cfg)
