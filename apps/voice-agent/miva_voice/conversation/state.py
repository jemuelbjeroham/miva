"""Conversation state machine (code, not the model). Decides whether Gemini Live may be connected at all.

LISTENING --wake--> ENGAGED --timeout--> LISTENING
any --announce--> ANNOUNCING --done--> ENGAGED
any --stop/wait--> LISTENING (+ cancel pending actions)
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from enum import StrEnum

from ..core.clock import Clock

log = logging.getLogger(__name__)


class ConvState(StrEnum):
    LISTENING = "listening"
    ENGAGED = "engaged"
    ANNOUNCING = "announcing"


Listener = Callable[[ConvState, ConvState, str], None]


class ConversationStateMachine:
    def __init__(self, clock: Clock, engaged_window_s: float = 25.0) -> None:
        self.clock, self.window = clock, engaged_window_s
        self.state = ConvState.LISTENING
        self._deadline: float | None = None
        self._listeners: list[Listener] = []

    def on_change(self, fn: Listener) -> None:
        self._listeners.append(fn)

    def _go(self, new: ConvState, reason: str) -> None:
        old, self.state = self.state, new
        if old != new:
            log.info("conversation state", extra={"from": old, "to": new, "reason": reason})
            for fn in self._listeners:
                fn(old, new, reason)

    def wake(self) -> None:
        self._deadline = self.clock.monotonic() + self.window
        self._go(ConvState.ENGAGED, "wake word")

    def activity(self) -> None:
        """A human spoke (or MIVA answered) while engaged: extend the follow-up window."""
        if self.state == ConvState.ENGAGED:
            self._deadline = self.clock.monotonic() + self.window

    def announce(self) -> None:
        self._go(ConvState.ANNOUNCING, "backend update")

    def announced(self) -> None:
        self._deadline = self.clock.monotonic() + self.window
        self._go(ConvState.ENGAGED, "announcement done")

    def stop(self) -> None:
        self._deadline = None
        self._go(ConvState.LISTENING, "stop/wait")

    def tick(self) -> None:
        if self.state == ConvState.ENGAGED and self._deadline is not None and self.clock.monotonic() >= self._deadline:
            self._deadline = None
            self._go(ConvState.LISTENING, "engaged window expired")

    @property
    def live_allowed(self) -> bool:
        return self.state != ConvState.LISTENING
