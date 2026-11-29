"""Detection rules, severity verdicts and the shared incident state.

The incident state is what every agent working an incident reads and writes (Redis for fast access, Firestore
for history). Each section has exactly one writer (`SECTION_OWNERS`), so agents running in parallel can't
overwrite each other's work. Text from logs and models in here is UNTRUSTED: fence it before showing it to a model.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .models import FaultDomain, IncidentStatus, LogEvent, Severity, Signal, Team, TimelineEntry


def _now() -> datetime:
    return datetime.now(UTC)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ================================================================== detection rules (data, never code)

Op = Literal[">", ">=", "<", "<=", "==", "!="]
RuleId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{2,60}$")]


class _RuleBase(_Strict):
    id: RuleId
    description: Annotated[str, Field(max_length=300)]
    enabled: bool = True
    systems: list[str] = Field(default_factory=list)  # empty = any system
    fault_domain: FaultDomain
    min_severity: Severity = Severity.SEV4
    window_s: Annotated[float, Field(ge=1, le=3600)] = 30
    cooldown_s: Annotated[float, Field(ge=0, le=86_400)] = 120  # one Signal per (rule, channel) per cooldown
    summary: Annotated[str, Field(max_length=200)]  # "{channel} side {side}: ..." placeholders only


class ThresholdRule(_RuleBase):
    """`attr` compared with `value` on at least `min_count` events in the window."""

    kind: Literal["threshold"] = "threshold"
    attr: Annotated[str, Field(max_length=60)]
    op: Op
    value: float | int | str | bool
    min_count: Annotated[int, Field(ge=1, le=1000)] = 1


class MatchRule(_RuleBase):
    """Every `attrs` pair equal (and `level` if set) on at least `min_count` events in the window."""

    kind: Literal["match"] = "match"
    attrs: dict[str, float | int | str | bool] = Field(default_factory=dict)
    level: str | None = None
    min_count: Annotated[int, Field(ge=1, le=1000)] = 1


class RateRule(_RuleBase):
    """At least `min_count` events at `level` in the window (error bursts)."""

    kind: Literal["rate"] = "rate"
    level: str = "ERROR"
    min_count: Annotated[int, Field(ge=1, le=10_000)]


class AbsenceRule(_RuleBase):
    """No event from `systems` on a channel for `silence_s` after it was seen at least once (heartbeat lost)."""

    kind: Literal["absence"] = "absence"
    silence_s: Annotated[float, Field(ge=1, le=3600)]


class DisagreementRule(_RuleBase):
    """One system reports a fault (`claim`) while another reports healthy (`contradiction`) in the window."""

    kind: Literal["disagreement"] = "disagreement"
    claim_system: str
    claim: dict[str, float | int | str | bool]
    contradiction_system: str
    contradiction: dict[str, float | int | str | bool]


DetectionRule = Annotated[
    ThresholdRule | MatchRule | RateRule | AbsenceRule | DisagreementRule, Field(discriminator="kind")
]


class RuleSet(_Strict):
    version: Annotated[int, Field(ge=1)] = 1
    rules: list[DetectionRule]


class DryRunResult(_Strict):
    """Replay of the recent window through the current and the proposed rule."""

    replayed_events: int
    window_s: float
    fires_before: int
    fires_after: int


class RuleChangeProposal(_Strict):
    """A rule change drafted from chat or voice. Never applied without an approval (approval pipeline: TODO)."""

    id: str = Field(default_factory=lambda: f"RCP-{uuid4().hex[:8]}")
    created_at: datetime = Field(default_factory=_now)
    action: Literal["add", "update", "disable"]
    rule: DetectionRule
    rationale: Annotated[str, Field(max_length=600)]  # UNTRUSTED (model-written)
    requested_by: str  # transport identity of who asked (console seat / Meet speaker), never the model
    status: Literal["pending_approval", "rejected", "applied"] = "pending_approval"
    problems: list[str] = Field(default_factory=list)  # deterministic checks that failed (blocks applying)
    dry_run: DryRunResult | None = None
    base_version: int  # rule set version the proposal was drafted against


# ================================================================== severity


class SeverityJudgments(_Strict):
    """Jev's answers (Noul probabilities, 0..1). Code maps them to a severity (`classify/severity.py`)."""

    on_air_impact_now: float = Field(ge=0, le=1)
    on_air_impact_soon: float = Field(ge=0, le=1)
    redundancy_lost: float = Field(ge=0, le=1)
    monitoring_only: float = Field(ge=0, le=1)


class SeverityVerdict(_Strict):
    label: Severity
    source: Literal["jev", "gemini", "rule_floor"]  # who settled it
    judgments: SeverityJudgments | None = None  # Jev's scores, when Jev answered
    row: str  # which row of the truth table decided (auditable)
    floor_applied: bool = False  # the rule's min_severity raised the label
    needs_review: bool = False  # unsettled or fallback: a person should confirm
    model: str | None = None  # e.g. "jev-1.14.0"
    reason: Annotated[str | None, Field(max_length=600)] = None  # Gemini fallback's one-line reason (UNTRUSTED)


# ================================================================== incident state sections


class DetectionSection(_Strict):
    signal: Signal
    rule_id: str
    fault_domain: FaultDomain | None = None
    owning_team: Team | None = None
    evidence_count: int = 0  # grows as repeat / related signals merge into the open incident
    related_rules: list[str] = Field(default_factory=list)  # other rules that fired on this channel meanwhile
    last_seen: datetime = Field(default_factory=_now)


class AlertSection(_Strict):
    level: Literal["critical", "warning"]
    sent_at: datetime = Field(default_factory=_now)
    sound: bool
    acknowledged_by: str | None = None  # transport identity
    acknowledged_at: datetime | None = None


class BridgeBrief(_Strict):
    """What the meeting manager's model writes. Invitees are NOT here: code picks them."""

    title: Annotated[str, Field(min_length=1, max_length=120)]
    description: Annotated[str, Field(max_length=1500)]
    impact: Annotated[str, Field(max_length=300)]


class BridgeSection(_Strict):
    status: Literal["creating", "awaiting_approval", "ready", "failed"]
    title: str | None = None
    meet_url: str | None = None
    invitees: list[str] = Field(default_factory=list)
    miva_joined: bool = False
    error: str | None = None


class Hypothesis(_Strict):
    cause: Annotated[str, Field(max_length=300)]
    likelihood: Literal["high", "medium", "low"]
    evidence: list[Annotated[str, Field(max_length=300)]] = Field(default_factory=list, max_length=8)


class TroubleshootStep(_Strict):
    n: Annotated[int, Field(ge=1, le=20)]
    action: Annotated[str, Field(max_length=300)]
    tool: str | None = None  # a tool in policies/actions.yaml, or None for a manual check
    why: Annotated[str, Field(max_length=300)]
    expected: Annotated[str | None, Field(max_length=300)] = None


class TroubleshootingPlan(_Strict):
    """Initial plan posted to the incident. Advisory: nothing in it runs without the executor + approvals."""

    summary: Annotated[str, Field(max_length=600)]
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=5)
    steps: list[TroubleshootStep] = Field(min_length=1, max_length=12)
    citations: list[str] = Field(default_factory=list, max_length=10)  # knowledge doc ids / past incident ids
    confidence: Literal["high", "medium", "low"]


class TroubleshootingSection(_Strict):
    status: Literal["gathering", "ready", "failed"]
    plan: TroubleshootingPlan | None = None
    evidence: dict[str, int] = Field(default_factory=dict)  # what was gathered: {"logs": 40, "runbooks": 2, ...}
    error: str | None = None


class AgentRun(_Strict):
    status: Literal["running", "done", "failed", "skipped", "timed_out"]
    started_at: datetime = Field(default_factory=_now)
    finished_at: datetime | None = None
    error: str | None = None


SectionName = Literal["detection", "severity", "alert", "bridge", "troubleshooting"]

# The only component allowed to write each section (enforced by the state store).
SECTION_OWNERS: dict[str, str] = {
    "detection": "controller",
    "severity": "controller",
    "alert": "alert_notifier",
    "bridge": "meeting_manager",
    "troubleshooting": "troubleshooting_agent",
}

SECTION_MODELS: dict[str, type[BaseModel]] = {
    "detection": DetectionSection,
    "severity": SeverityVerdict,
    "alert": AlertSection,
    "bridge": BridgeSection,
    "troubleshooting": TroubleshootingSection,
}


class IncidentState(_Strict):
    """GET /incidents/{id}/state: the live, shared picture of one incident."""

    incident_id: str
    version: int
    opened_at: datetime
    updated_at: datetime
    status: IncidentStatus
    channel: str | None = None
    summary: str  # UNTRUSTED (built from log fields)
    detection: DetectionSection | None = None
    severity: SeverityVerdict | None = None
    alert: AlertSection | None = None
    bridge: BridgeSection | None = None
    troubleshooting: TroubleshootingSection | None = None
    agents: dict[str, AgentRun] = Field(default_factory=dict)
    timeline: list[TimelineEntry] = Field(default_factory=list)  # newest last, capped


class StateChange(_Strict):
    """Published on every write (fan-out to WS /events and anyone following the incident)."""

    incident_id: str
    version: int
    section: str  # a SectionName, "agents", "timeline", "status" or "opened"
    ts: datetime = Field(default_factory=_now)


__all__ = [
    "AbsenceRule",
    "AgentRun",
    "AlertSection",
    "BridgeBrief",
    "BridgeSection",
    "DetectionRule",
    "DetectionSection",
    "DisagreementRule",
    "DryRunResult",
    "Hypothesis",
    "IncidentState",
    "LogEvent",
    "MatchRule",
    "RateRule",
    "RuleChangeProposal",
    "RuleSet",
    "SECTION_MODELS",
    "SECTION_OWNERS",
    "SectionName",
    "SeverityJudgments",
    "SeverityVerdict",
    "StateChange",
    "ThresholdRule",
    "TroubleshootStep",
    "TroubleshootingPlan",
    "TroubleshootingSection",
]
