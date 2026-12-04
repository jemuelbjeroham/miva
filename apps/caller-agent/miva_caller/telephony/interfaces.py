"""The telephony port: place a call that plays TwiML, read its status, hang it up. `twilio.py` implements it against
Twilio's REST API, `simulated.py` in memory (tests, demo, `caller.provider = "simulated"`)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from miva_contracts.caller import AttemptState

from ..directory import mask


@dataclass(frozen=True)
class ProviderCall:
    ref: str  # the provider's call id (Twilio CallSid)
    state: AttemptState
    duration_s: int | None = None


class TelephonyError(RuntimeError):
    """The provider refused or failed a request. `code` is the provider's error code (Twilio: 21219 = a trial
    account calling an unverified number, 21215 = the destination country is not enabled, ...). The message has any
    phone number in it masked."""

    def __init__(self, message: str, code: int | None = None, status: int | None = None) -> None:
        super().__init__(scrub_numbers(message))
        self.code, self.status = code, status


class Telephony(Protocol):
    name: str

    async def place(
        self, to: str, from_: str, twiml: str, *, status_url: str | None, ring_timeout_s: int, max_call_s: int
    ) -> ProviderCall: ...

    async def fetch(self, ref: str) -> ProviderCall: ...

    async def hangup(self, ref: str) -> None: ...

    async def own_numbers(self) -> list[str]:
        """The account's voice-capable numbers (E.164): where calls can come from."""
        ...

    async def aclose(self) -> None: ...


_NUMBER = re.compile(r"\+?\d[\d\s-]{6,}\d")


def scrub_numbers(text: str) -> str:
    return _NUMBER.sub(lambda m: mask(re.sub(r"[\s-]", "", m.group(0))), text)


# Twilio call status -> ours (https://www.twilio.com/docs/voice/api/call-resource#call-status-values)
STATUS: dict[str, AttemptState] = {
    "queued": "queued",
    "initiated": "queued",
    "ringing": "ringing",
    "in-progress": "in_progress",
    "answered": "in_progress",  # a status-callback event name
    "completed": "completed",
    "busy": "busy",
    "no-answer": "no_answer",
    "failed": "failed",
    "canceled": "canceled",
}


def state_of(provider_status: str | None) -> AttemptState:
    return STATUS.get((provider_status or "").lower(), "queued")
