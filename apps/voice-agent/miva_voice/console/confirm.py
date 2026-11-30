"""Operator confirmation, decided by code: an action that needs a "yes" (send the ticket, page on-call) waits
here until the operator says yes / no (their own transcribed words, or what they typed in the chat) or taps
Send / Cancel on the console.

The model can ask for confirmation, but it can never give it: there is no tool that confirms, and a "yes" only
counts if it is the operator's own speech that arrived after the readback was set. Anything unclear ("yes but
change the channel", "hmm") neither sends nor cancels.
"""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from miva_observability import get_logger

log = get_logger(__name__)
Reply = Literal["yes", "no"]

_YES = re.compile(
    r"^(yes|yeah|yep|yup|correct|confirmed?|that's right|that is right|right|go ahead|send it|do it|ok(ay)?"
    r"( send it| go ahead)?|sure|affirmative|page (them|him|her))\b",
    re.I,
)
_NO = re.compile(r"^(no|nope|don't|do not|cancel|stop|wait|hold on|not yet|negative|scrap that)\b", re.I)
_HEDGE = re.compile(r"\b(but|except|change|actually|not|wrong|instead|wait)\b", re.I)


def classify_reply(text: str) -> Reply | None:
    """A short, clear yes or no. Hedged or long answers are neither (the model asks again)."""
    t = " ".join(re.sub(r"[^\w' ]", " ", text).split()).lower()
    if not t or len(t.split()) > 8:
        return None
    if _NO.match(t):
        return "no"
    if _YES.match(t) and not _HEDGE.search(t):
        return "yes"
    return None


@dataclass
class Pending:
    kind: str  # "ticket" | "page"
    readback: str
    run: Callable[[], Awaitable[None]]
    on_decline: Callable[[], None] | None
    since: float


class ConfirmGate:
    """At most one action waits for the operator at a time; a newer request replaces the older one."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, ttl_s: float = 120.0) -> None:
        self.clock, self.ttl_s = clock, ttl_s
        self.pending: Pending | None = None

    def ask(
        self, kind: str, readback: str, run: Callable[[], Awaitable[None]], on_decline: Callable[[], None] | None = None
    ) -> None:
        if self.pending is not None and self.pending.kind != kind:
            log.info("confirmation replaced", extra={"old": self.pending.kind, "new": kind})
        self.pending = Pending(kind, readback, run, on_decline, self.clock())
        log.info("waiting for the operator to confirm", extra={"kind": kind})

    def waiting(self, kind: str | None = None) -> bool:
        p = self.pending
        if p is not None and self.clock() - p.since > self.ttl_s:
            log.info("confirmation expired", extra={"kind": p.kind})
            self.pending = None
            return False
        return p is not None and (kind is None or p.kind == kind)

    async def decide(self, accept: bool, *, via: Literal["voice", "text", "tap"]) -> str | None:
        """Run or drop the waiting action. Returns its kind, or None if nothing was waiting."""
        if not self.waiting():
            return None
        p, self.pending = self.pending, None
        assert p is not None
        log.info("operator decided", extra={"kind": p.kind, "accept": accept, "via": via})
        if accept:
            await p.run()
        elif p.on_decline is not None:
            p.on_decline()
        return p.kind

    async def heard(self, operator_text: str, *, via: Literal["voice", "text"] = "voice") -> str | None:
        """The operator's own words (their transcribed speech, or what they typed in the console chat).
        A clear yes / no decides; anything else waits."""
        if not self.waiting():
            return None
        reply = classify_reply(operator_text)
        if reply is None:
            return None
        return await self.decide(reply == "yes", via=via)
