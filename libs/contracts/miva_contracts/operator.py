"""Operator desk contracts: the voice agent's console session <-> MCP operator tools <-> backend `/operator/*`.

- `OperatorReport` is the ticket form MIVA fills in by asking the operator. Every free-text field is what a
  person said: UNTRUSTED. `reported_by` / `desk` come from the transport (console seat), never from a model.
- `ConsoleAlarm` is what the operator's console shows. It reaches models fenced, as data.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .models import LogEvent, Severity, Side, Team
from .tickets import CHANNEL_PATTERN

Channel = Annotated[str, Field(pattern=CHANNEL_PATTERN)]


def _now() -> datetime:
    return datetime.now(UTC)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConsoleAlarm(_Strict):
    """An alarm as the operator's console shows it (multiviewer / probes). UNTRUSTED."""

    source_id: Annotated[str, Field(max_length=64)]
    channel: Annotated[str | None, Field(max_length=40)] = None
    side: Side | None = None
    kind: Annotated[str, Field(max_length=40)]  # black, freeze, silence, loudness, lipsync, subtitles, no_signal
    severity: Literal["warning", "critical"]
    since: datetime | None = None
    value: Annotated[str | None, Field(max_length=60)] = None
    on_air: bool | None = None  # the source's tally: what viewers see (None: the console did not say)


class OperatorReport(_Strict):
    """The ticket form. Filled by MIVA from the console context and the operator's answers."""

    channel: Channel
    side: Side | None = None
    source_id: Annotated[str | None, Field(max_length=64)] = None
    symptom: Annotated[str, Field(min_length=3, max_length=500)]  # what they see / hear
    started: Annotated[str, Field(min_length=1, max_length=100)]  # "about 5 minutes ago", "since 14:02"
    on_air: bool  # is the affected output on air
    viewer_impact: Annotated[str, Field(min_length=1, max_length=300)]  # "black screen for viewers", "none yet"
    tried: Annotated[str | None, Field(max_length=500)] = None  # what the operator already did
    programme: Annotated[str | None, Field(max_length=120)] = None
    alarms: list[ConsoleAlarm] = Field(default_factory=list, max_length=20)  # on the console when reported
    reported_by: Annotated[str, Field(min_length=1, max_length=120)]  # transport identity
    desk: Annotated[str | None, Field(max_length=60)] = None


class ReportOutcome(_Strict):
    """POST /operator/reports -> what MIVA reads back to the operator."""

    incident_id: str
    merged: bool  # the report joined an incident already open on this channel
    severity: Severity | None  # None: triage did not finish in time (the ticket is raised as medium, re-rated later)
    ticket_id: str
    ticket_url: str | None = None
    ticket_reused: bool  # an open ticket for the same issue already existed: no new ticket
    related_tickets: list[str] = Field(default_factory=list)  # other open tickets on the channel, linked in the new one
    match_score: float | None = None  # duplicate matcher score against the best open ticket


class OnCallPageRequest(_Strict):
    channel: Channel
    reason: Annotated[str, Field(min_length=3, max_length=300)]  # UNTRUSTED
    requested_by: Annotated[str, Field(min_length=1, max_length=120)]  # transport identity


class OnCallPageResult(_Strict):
    paged: bool
    deduped: bool = False  # the same channel was paged within the dedupe window: not paged again
    team: Team
    person: str | None = None  # display name of who was paged (from policies/oncall.yaml)
    incident_id: str | None = None
    detail: str = ""


class BridgeRequest(_Strict):
    channel: Channel
    requested_by: Annotated[str, Field(min_length=1, max_length=120)]


class BridgeResult(_Strict):
    status: Literal["creating", "ready", "exists", "no_incident", "failed"]
    incident_id: str | None = None
    meet_url: str | None = None
    detail: str = ""


class ChannelLogs(_Strict):
    """GET /channels/{channel}/logs: recent log lines from the detector window. Messages are UNTRUSTED."""

    channel: str
    minutes: float
    lines: list[LogEvent] = Field(default_factory=list)


class IncidentBrief(_Strict):
    incident_id: str
    severity: Severity | None = None
    status: str
    summary: str  # UNTRUSTED
    ticket_id: str | None = None
    bridge_url: str | None = None
    opened_at: datetime
    progress: str | None = None  # what MIVA is doing on it, e.g. "plan rev 1: step 2 of 4 waiting for approval"
    findings: list[str] = Field(default_factory=list)  # no plan (not enough documents): what MIVA found so far
    not_found: list[str] = Field(default_factory=list)  # ...and what it could not find


class ChannelFacts(_Strict):
    channel: str
    open_incidents: list[IncidentBrief] = Field(default_factory=list)
    health: list[str] = Field(default_factory=list)  # "playout A ok", "probe B down" (latest per system / side)


class OperatorVoiceContext(_Strict):
    """GET /operator/voice-context: backend facts for the channels the operator is looking at."""

    channels: list[ChannelFacts] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=_now)


__all__ = [
    "BridgeRequest",
    "BridgeResult",
    "ChannelFacts",
    "ChannelLogs",
    "ConsoleAlarm",
    "IncidentBrief",
    "OnCallPageRequest",
    "OnCallPageResult",
    "OperatorReport",
    "OperatorVoiceContext",
    "ReportOutcome",
]
