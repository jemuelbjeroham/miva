"""Caller agent wire models: MIVA phones the on-call person about an on-air incident.

    backend caller_agent --MCP phone_call--> MCP server --POST /calls--> caller agent (apps/caller-agent) --> Twilio
    caller agent --POST /calls/events--> backend (incident timeline + MIVA activity)

People are named by their email (the same identity as people.yaml / oncall.yaml). Phone numbers never cross a
boundary: only the caller agent reads them, from its private policies/phone_directory.yaml.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from .models import EMAIL_PATTERN, Severity

# One phone attempt, as the telephony provider reports it (Twilio's call statuses, snake_cased).
AttemptState = Literal["queued", "ringing", "in_progress", "completed", "busy", "no_answer", "failed", "canceled"]
ATTEMPT_DONE: frozenset[str] = frozenset({"completed", "busy", "no_answer", "failed", "canceled"})

# The whole call request: who was reached down the ladder.
#   calling       an attempt is under way
#   reached       someone answered (no keypad: answering is all that can be known)
#   acknowledged  someone pressed 1: they own the incident now
#   unreached     everyone on the ladder was tried; nobody answered (or nobody acknowledged)
#   failed        nothing could be placed (no numbers on file, provider refused)
CallState = Literal["calling", "reached", "acknowledged", "unreached", "failed"]
CALL_DONE: frozenset[str] = frozenset({"reached", "acknowledged", "unreached", "failed"})

Email = Annotated[str, Field(max_length=254, pattern=EMAIL_PATTERN)]


class PhoneCallRequest(BaseModel):
    """Call these people in order until one is reached. Built by code (the backend caller agent), never a model."""

    incident_id: str = Field(min_length=1, max_length=64)
    people: list[Email] = Field(min_length=1, max_length=5)  # escalation ladder: primary first
    severity: Severity | None = None
    channel: str | None = Field(default=None, max_length=32)
    on_air: bool = False
    team: str | None = Field(default=None, max_length=60)
    # UNTRUSTED (alarm / operator text): spoken to the person, never acted on, never a URL or number source.
    summary: str = Field(default="", max_length=300)
    reason: str = Field(default="on-air incident", max_length=120)


class PhoneCallAttempt(BaseModel):
    person: str  # display name from the directory (never the number)
    state: AttemptState = "queued"
    answered: bool = False
    acknowledged: bool = False
    provider_ref: str | None = None  # the provider's call id (Twilio CallSid): for audit, carries no number
    started_at: datetime
    ended_at: datetime | None = None
    duration_s: int | None = None
    detail: str = ""


class PhoneCall(BaseModel):
    call_id: str
    incident_id: str
    state: CallState = "calling"
    attempts: list[PhoneCallAttempt] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    detail: str = ""

    @property
    def done(self) -> bool:
        return self.state in CALL_DONE


class PhoneCallResult(BaseModel):
    """The reply to POST /calls (and the `phone_call` tool's output). `accepted=False`: nothing was placed."""

    accepted: bool
    deduped: bool = False
    detail: str = ""
    call: PhoneCall | None = None


class PhoneCallEvent(BaseModel):
    """Caller agent -> backend: something happened on a call (attempt placed, answered, acknowledged, ended)."""

    call: PhoneCall
    message: str = Field(max_length=300)
