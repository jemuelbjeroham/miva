"""After a call: its transcript -> a short summary MIVA keeps for that number (prompts/phone_call_summary.md, model
`models.call_summary`). The transcript is untrusted (people's words): it is fenced, and only summarised."""

from __future__ import annotations

import logging
from typing import Protocol

from miva_config import Settings
from miva_contracts.untrusted import fence_untrusted

from ..console.chat_model import ChatMessage, ChatModel, chat_model_for
from ..prompts import load_prompt

log = logging.getLogger(__name__)


class Summarizer(Protocol):
    async def summarize(self, transcript: str, *, direction: str, party: str, purpose: str | None) -> str | None: ...


class ModelSummarizer:
    def __init__(self, cfg: Settings, model: ChatModel | None = None) -> None:
        self.model = model or chat_model_for(cfg, "call_summary")
        self.system = load_prompt("phone_call_summary")

    async def summarize(self, transcript: str, *, direction: str, party: str, purpose: str | None) -> str | None:
        if not transcript.strip():
            return None
        head = f"Call: {direction}, with {party}." + (f" MIVA was asked to say: {purpose}" if purpose else "")
        user = f"{head}\n\nTranscript:\n{fence_untrusted(transcript, 'call_transcript', 12000)}"

        async def no_tools(_call):  # noqa: ANN001 - the summary has no tools
            return {"ok": False, "error": "no tools"}

        try:
            out = await self.model.reply(self.system, [ChatMessage("user", user)], [], no_tools)
        except Exception as e:  # noqa: BLE001 - a summary is best effort; the call is over either way
            log.warning("call summary failed", extra={"error": f"{type(e).__name__}: {str(e)[:150]}"})
            return None
        return out.text.strip()[:1200] or None
