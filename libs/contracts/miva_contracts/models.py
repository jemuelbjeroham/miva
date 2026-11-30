"""Shared Pydantic contracts. Everything that crosses a service or agent boundary is one of these."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any
from uuid import uuid4

from pydantic import BaseModel, Field


def _now() -> datetime:
    return datetime.now(UTC)


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


class Side(StrEnum):
    A = "A"
    B = "B"


class FaultDomain(StrEnum):
    SOURCE = "source"
    PLAYOUT = "playout"
    MONITORING = "monitoring"


class Team(StrEnum):
    VIDEO_ENGINEERING = "video_engineering"
    PLAYOUT_SRE = "playout_sre"
    MONITORING_MANAGEMENT = "monitoring_management"
    CONTROL_ROOM = "control_room"


class Severity(StrEnum):
    SEV1 = "SEV1"
    SEV2 = "SEV2"
    SEV3 = "SEV3"
    SEV4 = "SEV4"


class RiskTier(StrEnum):
    READ_ONLY = "read_only"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    FORBIDDEN = "forbidden"


class ToolAgent(StrEnum):
    """Who is calling a tool. Picked by the MCP endpoint the caller connects to (/agents/<agent>/mcp), never by
    a model. `policies/tool_access.yaml` lists the tools each one may call."""

    BACKEND = "backend"  # incident agents: meeting manager, ticket desk, on-call pager
    MEETING = "meeting"  # MIVA on a Meet bridge
    OPERATOR = "operator"  # MIVA on the operator console's push-to-talk
    SRE = "sre"  # MIVA on the SRE console's push-to-talk


class IncidentStatus(StrEnum):
    DETECTED = "detected"
    CONFIRMING = "confirming"
    TRIAGED = "triaged"
    PLANNING = "planning"
    EXECUTING = "executing"
    ESCALATED = "escalated"
    MITIGATED = "mitigated"
    REVIEW = "review"
    CLOSED = "closed"


# ---------- telemetry ----------
class LogEvent(BaseModel):
    ts: datetime = Field(default_factory=_now)
    system: str  # e.g. "playout", "ingest", "probe", "source"
    channel: str | None = None
    side: Side | None = None
    level: str = "INFO"
    message: str  # UNTRUSTED text
    attrs: dict[str, Any] = Field(default_factory=dict)


class Signal(BaseModel):
    """Emitted by the monitor when a detector fires."""

    id: str = Field(default_factory=lambda: _id("SIG"))
    ts: datetime = Field(default_factory=_now)
    detector: str
    channel: str | None = None
    summary: str
    evidence: list[LogEvent] = Field(default_factory=list)
    # Set by the rule engine (all optional so hand-built Signals still work):
    side: Side | None = None
    fault_domain: FaultDomain | None = None  # from the rule: decides the owning team (policies/routing.yaml)
    min_severity: Severity | None = None  # floor: the classifier can raise severity, never lower it below this
    rule_version: int | None = None
    facts: dict[str, Any] = Field(default_factory=dict)  # code-known facts (on_air, duration_s, backup status)


class HealthSample(BaseModel):
    """One health reading for a simulated system (polled by the backend). Folded into the detector window."""

    ts: datetime = Field(default_factory=_now)
    system: str  # "playout" | "source" | "probe" | "encoder" ...
    channel: str | None = None
    side: Side | None = None
    status: str = "ok"  # "ok" | "degraded" | "down"
    metrics: dict[str, float | int | str | bool] = Field(default_factory=dict)


# ---------- people & speech ----------
class SpeakerTrust(StrEnum):
    """How sure we are about who is talking. Identity comes from the source, never from the voice."""

    HIGH = "high"  # console: one signed-in seat per person
    MEDIUM = "medium"  # Meet: single active speaker, domain-restricted meeting, roster match
    LOW = "low"  # Meet: name only / not on the roster
    UNKNOWN = "unknown"  # overlapping speech or no active-speaker signal


APPROVAL_TRUST = frozenset({SpeakerTrust.HIGH, SpeakerTrust.MEDIUM})


class Speaker(BaseModel):
    speaker_id: str  # stable per stream / Meet participant
    display_name: str
    role: str | None = None  # must match policies/roles.yaml
    email: str | None = None
    trust: SpeakerTrust = SpeakerTrust.UNKNOWN

    @classmethod
    def unknown(cls) -> Speaker:
        return cls(speaker_id="unknown", display_name="Unknown speaker")

    @classmethod
    def miva(cls) -> Speaker:
        """MIVA itself (its spoken replies). No role, LOW trust: its own words can never approve anything."""
        return cls(speaker_id="miva", display_name="MIVA", trust=SpeakerTrust.LOW)


class Utterance(BaseModel):
    id: str = Field(default_factory=lambda: _id("UTT"))
    ts: datetime = Field(default_factory=_now)  # speech start
    end_ts: datetime | None = None
    speaker: Speaker
    text: str  # UNTRUSTED text
    source: str = "console"  # "console" | "meet" | "miva" (MIVA's own spoken reply)
    session_id: str | None = None
    incident_id: str | None = None
    is_final: bool = True
    overlap: bool = False  # more than one person talking: never usable for approvals
    confidence: float | None = Field(default=None, ge=0, le=1)


class KeyframeRef(BaseModel):
    """A settled screen-share frame. Pixels stay on the bot host; only redacted copies ever leave it."""

    id: str = Field(default_factory=lambda: _id("KF"))
    ts: datetime = Field(default_factory=_now)
    session_id: str
    incident_id: str | None = None
    phash: str
    presenter: str | None = None
    width: int
    height: int
    path: str  # local path on the bot host
    tagged: bool = False  # someone pointed at it ("look at this", "on screen")


# ---------- classification (Jev) ----------
class Classification(BaseModel):
    label: str
    confidence: float = Field(ge=0, le=1)
    model: str  # "jev" or "gemini-fallback"


# ---------- planning ----------
class PlanStep(BaseModel):
    n: int
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    purpose: str
    expected: str | None = None  # what success looks like, used by the executor to detect surprises


class Plan(BaseModel):
    id: str = Field(default_factory=lambda: _id("PLAN"))
    incident_id: str
    hypothesis: str
    steps: list[PlanStep]
    citations: list[str] = Field(default_factory=list)  # RAG doc ids


# ---------- actions & approvals ----------
class ActionRequest(BaseModel):
    incident_id: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    requested_by: str  # agent name


class PendingAction(BaseModel):
    token: str
    request: ActionRequest
    readback: str  # what MIVA says aloud before asking for approval
    approver_roles: list[str]
    expires_at: datetime
    risk_tier: RiskTier | None = None  # from policies/actions.yaml (for the console's approval card)


class Approval(BaseModel):
    token: str
    speaker: Speaker
    approved: bool
    ts: datetime = Field(default_factory=_now)


class ActionResult(BaseModel):
    ok: bool
    tool: str
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    status: str = "done"  # "done" | "pending_approval" | "denied"
    pending: PendingAction | None = None


# ---------- incidents ----------
class TimelineEntry(BaseModel):
    ts: datetime = Field(default_factory=_now)
    actor: str
    event: str


class Incident(BaseModel):
    id: str = Field(default_factory=lambda: _id("INC"))
    created_at: datetime = Field(default_factory=_now)
    status: IncidentStatus = IncidentStatus.DETECTED
    channel: str | None = None
    summary: str
    severity: Classification | None = None
    fault_domain: Classification | None = None
    owning_team: Team | None = None
    signal_ids: list[str] = Field(default_factory=list)
    meet_uri: str | None = None
    timeline: list[TimelineEntry] = Field(default_factory=list)


# ---------- voice agent / meet bot ----------
class JoinRequest(BaseModel):
    meet_url: str
    incident_id: str | None = None
    domain_restricted: bool = True  # MIVA created the space (createSpace) with domain-only access


class MeetingStatus(BaseModel):
    active: bool
    session_id: str | None = None
    meet_url: str | None = None
    incident_id: str | None = None
    conversation_state: str | None = None
    workers: list[str] = Field(default_factory=list)
    utterances: int = 0
    keyframes: int = 0


# ---------- meeting tools (MCP server <-> voice agent) ----------
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
Email = Annotated[str, Field(pattern=EMAIL_PATTERN, max_length=254)]


class ChatMessage(BaseModel):
    """One message read from the Meet chat panel. `sender` and `text` are UNTRUSTED (typed by participants)."""

    id: str
    sender: str
    text: str
    time_label: str | None = None  # as Meet shows it ("14:22"); no date


class ChatSendRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class ScreenShareRequest(BaseModel):
    """Post the latest shared-screen keyframe to chat as text (Meet chat accepts no images)."""

    mode: str = Field(default="extract", pattern="^(extract|summary)$")  # verbatim text | short summary
    focus: str | None = Field(default=None, max_length=300)  # e.g. "the error lines"


class AddParticipantRequest(BaseModel):
    email: Email


class MeetActionResult(BaseModel):
    ok: bool
    detail: str = ""
    messages: list[ChatMessage] = Field(default_factory=list)  # chat reads
    posted: str | None = None  # text MIVA posted (chat sends, screen shares)


class CreateMeetingRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    attendees: list[Email] = Field(default_factory=list, max_length=50)
    start: datetime | None = None  # None = now
    duration_minutes: int = Field(default=30, ge=5, le=480)
    description: str | None = Field(default=None, max_length=2000)


class CreatedMeeting(BaseModel):
    event_id: str
    meet_url: str
    calendar_url: str | None = None
    start: datetime
    end: datetime
    attendees: list[str] = Field(default_factory=list)  # Calendar emailed each of these an invite


class WebResult(BaseModel):
    title: str
    url: str
    snippet: str = ""  # UNTRUSTED web text
    content: str | None = None  # page text (UNTRUSTED), only for search-with-content, truncated
    score: float | None = None


class WebSearchResponse(BaseModel):
    query: str
    answer: str | None = None  # provider's short answer (UNTRUSTED)
    results: list[WebResult] = Field(default_factory=list)
