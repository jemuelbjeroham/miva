"""In-memory telephony: records calls and plays out a scripted outcome per number. The default outcome is
"answered, then completed". Used by tests and when `caller.provider = "simulated"` (no phone rings)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from miva_contracts.caller import AttemptState
from miva_observability import get_logger

from ..directory import mask
from .interfaces import ProviderCall, TelephonyError

log = get_logger(__name__)


@dataclass
class SimCall:
    ref: str
    to: str
    from_: str
    twiml: str
    status_url: str | None
    states: list[AttemptState]  # what each fetch returns, in order (the last one repeats)
    fetches: int = 0
    hung_up: bool = False


@dataclass
class SimulatedTelephony:
    name: str = "simulated"
    numbers: list[str] = field(default_factory=lambda: ["+15550100000"])
    # number -> the states its calls go through; default: ringing, answered, completed
    script: dict[str, list[AttemptState]] = field(default_factory=dict)
    refuse: dict[str, TelephonyError] = field(default_factory=dict)  # number -> error raised by place()
    calls: list[SimCall] = field(default_factory=list)
    by_ref: dict[str, SimCall] = field(default_factory=dict)
    placed_to: defaultdict[str, int] = field(default_factory=lambda: defaultdict(int))

    async def place(
        self, to: str, from_: str, twiml: str, *, status_url: str | None, ring_timeout_s: int, max_call_s: int
    ) -> ProviderCall:
        if to in self.refuse:
            raise self.refuse[to]
        ref = f"CA{len(self.calls) + 1:032d}"
        states = list(self.script.get(to) or ["ringing", "in_progress", "completed"])
        c = SimCall(ref, to, from_, twiml, status_url, states)
        self.calls.append(c)
        self.by_ref[ref] = c
        self.placed_to[to] += 1
        log.info("call placed (simulated)", extra={"call_sid": ref, "to": mask(to)})
        return ProviderCall(ref=ref, state="queued")

    async def fetch(self, ref: str) -> ProviderCall:
        c = self.by_ref[ref]
        state = "canceled" if c.hung_up else c.states[min(c.fetches, len(c.states) - 1)]
        c.fetches += 1
        return ProviderCall(ref=ref, state=state, duration_s=20 if state == "completed" else None)

    async def hangup(self, ref: str) -> None:
        self.by_ref[ref].hung_up = True

    async def own_numbers(self) -> list[str]:
        return list(self.numbers)

    async def aclose(self) -> None:
        return None
