"""Compaction agent: console chat turns -> a rolling summary, and when the chat closes, a title and a short
description of what it was about (Gemini, structured output; template fallback without a model).

- Input: the conversation's previous summary plus the turns to fold in, all fenced as untrusted (people's
  words, MIVA's replies, tool statuses). `final` = the conversation is closing: describe the whole chat.
- Output: `Compaction` (summary, title, description), scrubbed of links and addresses and cut to size by code.
Pure: no store, no tools. `Conversations` (conversations/service.py) decides which turns to fold and writes the
result. Runs standalone: `await CompactionAgent(llm).run(CompactionInput(...))`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal

from miva_contracts.conversations import ConsoleKind, ConversationTurn
from miva_contracts.untrusted import fence_untrusted
from miva_observability import get_logger
from pydantic import BaseModel, Field

from .llm import StructuredLLM, load_prompt
from .meeting_manager import scrub

log = get_logger(__name__)
NAME = "compaction_agent"
_SPEAKER = {"user": "Person", "miva": "MIVA", "tool": "Tool", "note": "MIVA note"}


class CompactionDraft(BaseModel):
    """What the model writes."""

    summary: str = Field(description="Everything later turns may need: facts, ids, decisions, open items.")
    title: str = Field(description="A few words naming the topic, e.g. 'CH-04 A black, ticket T-1001'.")
    description: str = Field(description="One or two sentences: what the chat was about and how it ended.")


@dataclass(frozen=True)
class CompactionInput:
    console: ConsoleKind
    previous_summary: str | None
    turns: list[ConversationTurn]
    final: bool = False
    title: str | None = None  # current title (kept as the hint for continuity)


@dataclass(frozen=True)
class Compaction:
    summary: str
    title: str
    description: str
    source: Literal["model", "template"]
    error: str | None = None
    folded: int = field(default=0)


@dataclass(frozen=True)
class Limits:
    max_chars: int = 40_000  # transcript budget per run
    summary_chars: int = 4000
    title_chars: int = 60
    description_chars: int = 200


def transcript(turns: list[ConversationTurn], max_chars: int) -> str:
    """One line per turn. Over budget: keep the start and the end (the end matters most for what is open)."""
    lines = []
    for t in turns:
        who = _SPEAKER[t.role] + (f" ({t.tool})" if t.tool else "")
        lines.append(f"{t.at:%H:%M:%S} {who}: {' '.join(t.text.split())[:1200]}")
    text = "\n".join(lines)
    if len(text) <= max_chars:
        return text
    head, tail = text[: max_chars * 3 // 10], text[-(max_chars * 7 // 10) :]
    log.info("chat transcript trimmed for compaction", extra={"chars": len(text), "kept": max_chars})
    return f"{head.rsplit(chr(10), 1)[0]}\n[... middle of the chat left out ...]\n{tail.split(chr(10), 1)[-1]}"


def build_prompt(inp: CompactionInput, limits: Limits) -> str:
    mode = (
        "FINAL: the conversation is closing. Fold everything into the summary and describe the whole chat."
        if inp.final
        else "ROLLING: fold these older turns into the summary; the chat goes on."
    )
    parts = [
        f"Console: {inp.console}. Mode: {mode}",
        f"Limits: summary at most {limits.summary_chars} characters, title at most {limits.title_chars}, "
        f"description at most {limits.description_chars}.",
        "Current title:\n" + fence_untrusted(inp.title or "(none)", "title", 200),
        "Summary so far:\n" + fence_untrusted(inp.previous_summary or "(none yet)", "summary", limits.summary_chars),
        "Turns to fold in:\n"
        + fence_untrusted(transcript(inp.turns, limits.max_chars) or "(none)", "chat", limits.max_chars + 200),
    ]
    return "\n\n".join(parts)


def _one_line(text: str, n: int) -> str:
    t = " ".join(text.split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _clean(text: str, n: int) -> str:
    return _one_line(scrub(text), n) if n <= 300 else scrub(text).strip()[:n]


def template(inp: CompactionInput, limits: Limits, error: str | None = None) -> Compaction:
    """No model: keep the facts word for word (shortened), so nothing said is lost; a person can rename."""
    lines = [
        f"{_SPEAKER[t.role]}{f' ({t.tool})' if t.tool else ''}: {_one_line(t.text, 240)}"
        for t in inp.turns
        if t.text.strip()
    ]
    summary = "\n".join(x for x in [inp.previous_summary or "", *lines] if x)
    if len(summary) > limits.summary_chars:  # keep the newest lines: they hold what is still open
        summary = "[earlier turns shortened]\n" + summary[-(limits.summary_chars - 30) :].split("\n", 1)[-1]
    first_user = next((t.text for t in inp.turns if t.role == "user" and t.text.strip()), None)
    title = inp.title or (_one_line(first_user, limits.title_chars) if first_user else f"{inp.console} chat")
    asked = f"Asked MIVA: {_one_line(first_user, limits.description_chars - 40)}" if first_user else "Chat with MIVA"
    tools = sorted({t.tool for t in inp.turns if t.tool})
    used = f" Tools: {', '.join(tools)}." if tools else ""
    description = _one_line(f"{asked}.{used}", limits.description_chars)
    return Compaction(
        _clean(summary, limits.summary_chars),
        _clean(title, limits.title_chars),
        _clean(description, limits.description_chars),
        "template",
        error,
        len(inp.turns),
    )


class CompactionAgent:
    name = NAME

    def __init__(self, llm: StructuredLLM | None = None, limits: Limits | None = None) -> None:
        self.llm, self.limits = llm, limits or Limits()

    async def run(self, inp: CompactionInput) -> Compaction:
        lim, t0 = self.limits, time.perf_counter()
        if self.llm is None or not inp.turns:
            out = template(inp, lim)
        else:
            try:
                d = await self.llm.generate(CompactionDraft, load_prompt(NAME), build_prompt(inp, lim))
                out = Compaction(
                    _clean(d.summary, lim.summary_chars) or (inp.previous_summary or ""),
                    _clean(d.title, lim.title_chars) or (inp.title or f"{inp.console} chat"),
                    _clean(d.description, lim.description_chars) or "Chat with MIVA",
                    "model",
                    folded=len(inp.turns),
                )
                if scrub(d.summary) != d.summary or scrub(d.description) != d.description:
                    log.warning("compaction scrubbed: links or addresses removed")
            except Exception as e:  # noqa: BLE001 - template keeps every fact; the chat goes on
                log.warning("compaction model failed: template used", exc_info=True)
                out = template(inp, lim, error=f"model failed: {type(e).__name__}")
        log.info(
            "chat compacted",
            extra={
                "console": inp.console,
                "final": inp.final,
                "turns": len(inp.turns),
                "source": out.source,
                "summary_chars": len(out.summary),
                "ms": round((time.perf_counter() - t0) * 1000),
            },
        )
        return out
