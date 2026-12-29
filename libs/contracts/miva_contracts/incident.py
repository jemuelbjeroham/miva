"""Detection rules, severity verdicts and the shared incident state.

The incident state is what every agent working an incident reads and writes (Redis for fast access, Neo4j
for history). Each section has exactly one writer (`SECTION_OWNERS`), so agents running in parallel can't
overwrite each other's work. Text from logs and models in here is UNTRUSTED: fence it before showing it to a model.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .models import FaultDomain, IncidentStatus, LogEvent, Severity, Side, Signal, Team, TimelineEntry, Utterance
from .tickets import CHANNEL_PATTERN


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
    """One system reports a fault (`claim`) while another reports healthy (`contradiction`) in the window, on at
    least `min_count` of the claims (so a moment of real black in the programme, a fade, is not a probe fault)."""

    kind: Literal["disagreement"] = "disagreement"
    claim_system: str
    claim: dict[str, float | int | str | bool]
    contradiction_system: str
    contradiction: dict[str, float | int | str | bool]
    min_count: Annotated[int, Field(ge=1, le=1000)] = 1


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


class RoutingVerdict(_Strict):
    """Which fault domain (and so which team, policies/routing.yaml) an incident belongs to, and who settled it.
    rule = the detector rule names it; t1 = the correlator localised it confidently (no model); jev = Jev's
    Choice, settled by the truth table in code; gemini = the fallback when Jev is unsettled or down; fallback =
    nobody could say: routing.yaml's fallback_team, for a person to confirm."""

    domain: FaultDomain | None = None  # None only with source "fallback"
    team: Team
    source: Literal["rule", "t1", "jev", "gemini", "fallback"]
    row: str  # which row of the router's truth table decided (auditable)
    probabilities: dict[str, float] = Field(default_factory=dict)  # Jev's per-domain probabilities, when asked
    domain_shown: float | None = None  # Jev's companion noul: does the incident show where the fault is?
    needs_review: bool = False  # gemini / fallback / unsettled: a person should confirm the team
    model: str | None = None
    reason: Annotated[str | None, Field(max_length=400)] = None  # Gemini fallback's one-line reason (UNTRUSTED)


# ================================================================== T1: correlation and localisation (no model)


class Situation(_Strict):
    """What T1 (miva_backend/correlator, no model) makes of an incident's alarms over the estate topology: where the
    fault most likely is, which domain, how sure, what else it hits, whether the backup is healthy, and what changed
    upstream lately. Written only by the correlator; built by code from probes, component logs and the graph."""

    status: Literal["localised", "inconclusive", "suppressed"]  # suppressed: inside a maintenance window
    channel: str | None = None
    side: Side | None = None
    suspected_component: str | None = None  # topology id, e.g. "frame_sync-ch04-a"
    component_type: str | None = None  # source | link | playout | frame_sync | audio | encoder | probe
    fault_domain: FaultDomain | None = None
    confidence: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    confident: bool = False  # confidence >= the rules file's `confident_at`
    symptoms: list[str] = Field(default_factory=list)  # what the output probe shows: black, silence, lipsync, ...
    upstream: list[str] = Field(default_factory=list)  # the suspect's upstream chain, nearest first (<= 6 hops)
    affected_channels: list[str] = Field(default_factory=list)  # blast radius (downstream of the suspect)
    affected_paths: list[str] = Field(default_factory=list)
    redundancy: Literal["backup_healthy", "backup_degraded", "no_backup", "unknown"] = "unknown"
    recent_changes: list[str] = Field(default_factory=list)  # Change ids (+ one line) upstream in the last hours
    matched_rule_ids: list[str] = Field(default_factory=list)  # every rule whose `when` held, best first
    conflict: bool = False  # rules that held point at different domains
    reasons: list[Annotated[str, Field(max_length=300)]] = Field(default_factory=list, max_length=12)  # code-built
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)  # "log:frame_sync/A@10:02:11 ..."
    alarm_ids: list[str] = Field(default_factory=list)
    topology_version: str | None = None


class Change(_Strict):
    """POST /changes: a deploy, config change or maintenance on a component (from a change system, a person, or
    the simulator's chaos tools). T1 correlates incidents with recent upstream changes; an active maintenance window
    suppresses its alarms. Stored in the graph: (Change)-[:ON]->(Component)."""

    id: Annotated[str, Field(min_length=1, max_length=64)]
    type: Literal["deploy", "config", "maintenance"]
    component: Annotated[str, Field(min_length=1, max_length=80)]  # topology id
    at: datetime
    until: datetime | None = None  # maintenance: the window's end
    description: Annotated[str, Field(max_length=500)] = ""  # UNTRUSTED
    ticket_ref: Annotated[str | None, Field(max_length=64)] = None


class WatchSection(_Strict):
    """Written only by the incident watcher (miva_backend/watcher): what it saw on its last pass over the incident.
    The live health of the incident's scope (T1 re-checks, no model), recovery and relapse, the ticket's status in
    the ticket system, and what it did about it. Shared with every agent and console through the incident state."""

    health: Literal["unknown", "healthy", "unhealthy"] = "unknown"
    checked_at: datetime | None = None
    checks: int = 0
    healthy_since: datetime | None = None
    unhealthy_since: datetime | None = None
    mitigated_at: datetime | None = None  # set by the watcher after `healthy_hold_s` of health
    status_before: str | None = None  # the status it had before mitigation (restored on a relapse)
    relapses: int = 0
    last_relapse_at: datetime | None = None
    ticket_status: str | None = None  # open | closed (as the ticket system lists it)
    ticket_checked_at: datetime | None = None
    replans_requested: int = 0  # plans retried because something improved (findings -> T1 confident, relapse)
    escalated_steps: list[int] = Field(default_factory=list)  # approvals that waited too long and were escalated
    notes: list[Annotated[str, Field(max_length=300)]] = Field(default_factory=list, max_length=10)  # newest last


# ================================================================== incident state sections


class DetectionSection(_Strict):
    signal: Signal
    rule_id: str
    fault_domain: FaultDomain | None = None
    owning_team: Team | None = None
    evidence_count: int = 0  # grows as repeat / related signals merge into the open incident
    related_rules: list[str] = Field(default_factory=list)  # other rules that fired on this channel meanwhile
    last_seen: datetime = Field(default_factory=_now)
    routing: RoutingVerdict | None = None  # how fault_domain / owning_team were chosen (router agent)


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


class TroubleshootingFindings(_Strict):
    """No plan: the supporting documents were not there (or not relevant enough) to troubleshoot from. What MIVA
    found so far and what it could not find. Shared on the incident so every agent (bridge, consoles) knows."""

    summary: Annotated[str, Field(max_length=600)]  # what is known so far, and why there is no plan
    findings: list[Annotated[str, Field(max_length=300)]] = Field(min_length=1, max_length=8)  # each with its evidence
    not_found: list[Annotated[str, Field(max_length=300)]] = Field(default_factory=list, max_length=6)
    citations: list[str] = Field(default_factory=list, max_length=10)  # past incident / document ids used


class TroubleshootTurn(_Strict):
    """The troubleshooting model's answer on each turn: search the documents (code runs it, at most
    `agents.max_doc_searches` times per plan), or answer with a plan, or with findings only."""

    action: Literal["search_documents", "plan", "findings"]
    query: Annotated[str | None, Field(max_length=300)] = None  # search_documents: what to look for
    plan: TroubleshootingPlan | None = None  # action == plan
    findings: TroubleshootingFindings | None = None  # action == findings


class DocSearchNote(_Strict):
    """One document search the troubleshooting agent made (built by code from the retrieval result)."""

    query: Annotated[str, Field(max_length=300)]
    documents: list[str] = Field(default_factory=list)  # ids of the documents returned (above the floor)
    best_score: float = 0.0
    sufficient: bool = False
    reason: str | None = None


class TroubleshootingSection(_Strict):
    # findings: no plan to execute; what was found so far and what could not be found (not enough documents)
    status: Literal["gathering", "ready", "findings", "failed"]
    plan: TroubleshootingPlan | None = None
    findings: TroubleshootingFindings | None = None
    searches: list[DocSearchNote] = Field(default_factory=list, max_length=4)  # documents it searched for
    evidence: dict[str, int] = Field(default_factory=dict)  # what was gathered: {"logs": 40, "past_incidents": 5, ...}
    error: str | None = None
    revision: int = 0  # 0 = initial plan; n = the plan after the executor handed back n times
    replan_reason: Annotated[str | None, Field(max_length=600)] = None  # why the executor handed back (code-built)


# ================================================================== executor: the plan, run step by step

StepStatus = Literal[
    "pending",  # not reached yet
    "running",  # the tool call is in flight
    "waiting_approval",  # an action: waits for a person's Approve on the SRE console
    "done",  # ran, and the result looked as expected
    "unexpected",  # ran, but the result did not match what the plan expected (hand back to re-plan)
    "failed",  # the tool failed
    "rejected",  # a person rejected it: execution stops
    "expired",  # nobody decided before the approval ran out: execution stops (resume_plan asks again)
    "denied",  # the MCP dispatcher refused it (kill switch, limit, access): execution stops
    "manual",  # no tool, or the executor cannot run it: for a person on the bridge
    "skipped",  # not run because execution stopped before it
]


class StepRun(_Strict):
    """One plan step as the executor ran it. `output` and `observation` are UNTRUSTED (tool / model text)."""

    n: int
    action: Annotated[str, Field(max_length=300)]
    tool: str | None = None
    args: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    status: StepStatus = "pending"
    tier: str | None = None  # risk tier of the tool (read_only runs at once; anything else waits for approval)
    approval_token: str | None = None
    decided_by: Annotated[str | None, Field(max_length=200)] = None  # who approved / rejected it (the session)
    output: Annotated[str | None, Field(max_length=600)] = None
    observation: Annotated[str | None, Field(max_length=300)] = None  # executor's check against `expected`
    error: Annotated[str | None, Field(max_length=300)] = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ExecutionSection(_Strict):
    """Written only by the executor agent: what MIVA is doing on the incident right now, step by step.

    Every step change is a state write, so the consoles, MIVA on the bridge and the other agents see it live.
    """

    status: Literal["running", "waiting_approval", "done", "handed_back", "stopped", "failed"]
    plan_revision: int = 0  # which TroubleshootingSection.revision is being run
    current: int | None = None  # step number in flight
    steps: list[StepRun] = Field(default_factory=list)
    started_at: datetime = Field(default_factory=_now)
    finished_at: datetime | None = None
    requested_by: str = "controller"  # controller (automatic) or a console seat (handoff)
    reason: Annotated[str | None, Field(max_length=600)] = None  # why it handed back / stopped (code-built)
    resumes: int = 0  # times a person had MIVA ask again from the stopped step (MCP resume_plan; capped in config)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for s in self.steps:
            out[s.status] = out.get(s.status, 0) + 1
        return out


# ================================================================== learning loop: meeting -> summary -> knowledge


class MeetingTranscript(_Strict):
    """POST /meetings/transcript (voice agent -> backend) when MIVA leaves a bridge. Every line is UNTRUSTED."""

    incident_id: str
    session_id: str
    meet_url: str | None = None
    started_at: datetime | None = None
    ended_at: datetime = Field(default_factory=_now)
    utterances: list[Utterance] = Field(default_factory=list, max_length=5000)


class BridgeRoster(_Strict):
    """POST /meetings/roster (voice agent -> backend) while MIVA is on a bridge: who is in the call now, sent when it
    changes and as a heartbeat; `ended` when MIVA leaves. Names are Meet display names (UNTRUSTED)."""

    incident_id: str
    session_id: str
    participants: list[Annotated[str, Field(max_length=120)]] = Field(default_factory=list, max_length=100)
    miva_state: Literal["listening", "thinking", "speaking"] = "listening"
    ended: bool = False
    ts: datetime = Field(default_factory=_now)


Line = Annotated[str, Field(max_length=300)]


class IncidentSummary(_Strict):
    """What the summarizer drafts and the SRE edits and approves. Model-written text is UNTRUSTED until approved."""

    headline: Annotated[str, Field(min_length=1, max_length=160)]
    what_happened: Annotated[str, Field(min_length=1, max_length=1500)]
    impact: Annotated[str, Field(max_length=500)]
    root_cause: Annotated[str | None, Field(max_length=600)] = None  # None: not established on the call
    resolution: Annotated[str | None, Field(max_length=600)] = None  # what fixed it / what is holding it
    what_worked: list[Line] = Field(default_factory=list, max_length=8)  # checks / actions that helped
    follow_ups: list[Line] = Field(default_factory=list, max_length=10)


class SummarySection(_Strict):
    """Written only by the summarizer: the draft, then (after the SRE's review) the approved version."""

    status: Literal["drafting", "pending_review", "approved", "failed"]
    # model / template (no model available): drafted from a bridge transcript; review: no bridge, the SRE wrote it
    # in the close review (written as approved, by the summarizer, on the SRE's Close)
    source: Literal["model", "template", "review"] | None = None
    draft: IncidentSummary | None = None
    approved: IncidentSummary | None = None
    edited: bool = False  # the reviewer changed the draft before approving
    session_id: str | None = None
    utterances: int = 0
    drafted_at: datetime | None = None
    reviewed_by: str | None = None  # transport identity, never model output
    reviewed_at: datetime | None = None
    error: str | None = None


class RunbookStep(_Strict):
    n: int
    action: Annotated[str, Field(min_length=1, max_length=300)]
    tool: Annotated[str | None, Field(max_length=64)] = None  # a known MIVA tool (policies/actions.yaml), else None
    check: Annotated[str | None, Field(max_length=300)] = None  # how to tell the step worked


class RunbookDraft(_Strict):
    """A runbook the scribe drafted from a reviewed incident. A DRAFT (model-written, UNTRUSTED) until a person
    publishes it; nothing reads it as knowledge before then."""

    title: Annotated[str, Field(min_length=1, max_length=120)]
    rule_id: str | None = None  # the detector rule it applies to (code, from the incident)
    fault_domain: FaultDomain | None = None
    symptoms: list[Line] = Field(default_factory=list, max_length=6)
    steps: list[RunbookStep] = Field(min_length=1, max_length=12)
    source_incident: str


class RoutingChangeDraft(_Strict):
    """The scribe thinks this kind of incident belongs to another domain. routing.yaml is changed by a person."""

    rule_id: str | None = None
    current_domain: FaultDomain | None = None
    proposed_domain: FaultDomain
    proposed_team: Team  # routing.yaml's team for the proposed domain (code)
    reason: Annotated[str, Field(max_length=400)]  # UNTRUSTED


class ScribeSection(_Strict):
    """Written only by the scribe agent, after the summary is approved: drafts for a person to review. Nothing here
    is applied or published by MIVA: the alert-rule change is a pending RuleChangeProposal (with its dry run)."""

    status: Literal["drafting", "ready", "failed"]
    source: Literal["model", "template"] | None = None  # template = no model: a runbook from what worked
    runbook: RunbookDraft | None = None
    rule_proposal_id: str | None = None  # RuleChangeProposal id (detector rule editor), pending approval
    rule_change_request: Annotated[str | None, Field(max_length=600)] = None  # what was asked of the rule editor
    routing_change: RoutingChangeDraft | None = None
    problems: list[str] = Field(default_factory=list)  # what code dropped from the draft, and why
    requested_by: str | None = None  # the summary's reviewer (transport identity)
    drafted_at: datetime | None = None
    error: str | None = None


class ManualAction(_Strict):
    """An action a person asked MIVA for outside the plan (on the SRE console or the bridge: "restart the encoder"),
    run after a person approved it on the console. Recorded on the channel's open incident by code, so the close
    card, the ticket and the learning loop know what fixed it."""

    tool: Annotated[str, Field(max_length=80)]
    args: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    agent: Annotated[str, Field(max_length=40)]  # the MCP endpoint that asked (sre, meeting)
    approved_by: Annotated[str | None, Field(max_length=200)] = None  # from the approval (the transport), never a model
    ok: bool = True
    result: Annotated[str | None, Field(max_length=300)] = None  # code-built summary of the tool's result
    at: datetime = Field(default_factory=_now)

    def target(self) -> str:
        return " ".join(str(self.args[k]) for k in ("system", "channel", "side") if self.args.get(k) is not None)

    def line(self) -> str:
        where = {"sre": "SRE console", "meeting": "bridge"}.get(self.agent, self.agent)
        who = f", approved by {self.approved_by}" if self.approved_by else ""
        return (
            f"{self.tool} {self.target()}".strip() + f" (asked on the {where}{who})" + ("" if self.ok else ": failed")
        )


class ActionsSection(_Strict):
    """What people asked MIVA to do on this incident outside the plan, oldest first (action log, code only)."""

    items: list[ManualAction] = Field(default_factory=list, max_length=50)


class CloseReviewSection(_Strict):
    """Written only by the close desk (miva_backend/closing): after the watcher sees the fix hold, MIVA asks the SRE on
    the console whether the incident can be closed. `draft` is built by code from the incident (no model); the SRE
    edits it (or the meeting summary, when there was a bridge) and chooses Close or Monitor."""

    status: Literal["pending", "monitoring", "closed", "withdrawn"]  # withdrawn: the fault came back
    draft: IncidentSummary
    fix: list[Line] = Field(default_factory=list, max_length=12)  # what was done, step by step (code-built)
    opened_at: datetime = Field(default_factory=_now)
    ticket_updated: bool = False  # the fix was written to the ticket
    decided_by: Annotated[str | None, Field(max_length=200)] = None  # transport identity, never model output
    decided_at: datetime | None = None
    reviews: int = 1  # times MIVA asked (a relapse withdraws it; the next mitigation asks again)


class ClosureSection(_Strict):
    closed_at: datetime = Field(default_factory=_now)
    closed_by: str  # transport identity
    resolution_note: Annotated[str | None, Field(max_length=1000)] = None  # written by the person closing
    learned: bool = False  # added to incident knowledge (needs an approved summary or a resolution note)
    ticket_closed: bool = False  # its ticket was closed in the ticket system with it


class PastIncident(_Strict):
    """A closed incident as the knowledge base keeps it: the issue, the reviewed summary and its metadata.

    Built by code from the closed IncidentState (`learning/records.py`); the troubleshooting agent reads these.
    """

    incident_id: str
    opened_at: datetime
    closed_at: datetime
    duration_s: float
    channel: str | None = None
    rule_id: str | None = None
    related_rules: list[str] = Field(default_factory=list)
    fault_domain: FaultDomain | None = None
    severity: Severity | None = None
    owning_team: Team | None = None
    issue: str  # the detector's summary (UNTRUSTED)
    summary: IncidentSummary | None = None  # approved version only
    resolution_note: str | None = None
    plan_summary: str | None = None  # the initial troubleshooting plan, for contrast with what really happened
    citations: list[str] = Field(default_factory=list)  # runbooks / incidents the plan used
    reviewed_by: str | None = None

    def text(self) -> str:
        """Searchable text (and, later, what gets embedded)."""
        s = self.summary
        parts = [self.issue, self.resolution_note or ""]
        if s:
            parts += [s.headline, s.what_happened, s.root_cause or "", s.resolution or "", *s.what_worked]
        return "\n".join(p for p in parts if p)


class TroubleshootRequest(_Strict):
    """POST /troubleshoot: someone asks MIVA to troubleshoot an issue (chat / voice), no incident needed."""

    text: Annotated[str, Field(min_length=3, max_length=1000)]  # UNTRUSTED
    channel: Annotated[str | None, Field(max_length=40)] = None


class TroubleshootAdvice(_Strict):
    plan: TroubleshootingPlan | None
    source: Literal["model", "runbook", "incident", "none"]  # incident: the plan already posted on the incident
    findings: TroubleshootingFindings | None = None  # no plan: what was found, and what could not be
    searches: list[DocSearchNote] = Field(default_factory=list)
    evidence: dict[str, int] = Field(default_factory=dict)
    past_incidents: list[str] = Field(default_factory=list)  # ids of the closed incidents it learned from


class IncidentReport(_Strict):
    """POST /sre/reports (MCP `report_incident`): an SRE reports an issue by voice or chat. It becomes a `Signal`
    and goes through the same Jev severity classifier and incident controller as a detected anomaly."""

    channel: Annotated[str, Field(pattern=CHANNEL_PATTERN, max_length=40)]
    issue: Annotated[str, Field(min_length=3, max_length=500)]  # what the SRE sees (UNTRUSTED)
    on_air: bool | None = None  # None: the SRE did not say
    impact: Annotated[str | None, Field(max_length=300)] = None
    side: Side | None = None
    reported_by: Annotated[str, Field(min_length=1, max_length=120)]  # transport identity (console seat)


class IncidentReportOutcome(_Strict):
    incident_id: str
    merged: bool  # joined the incident already open on the channel (re-assessed with the report)
    severity: Severity | None  # None: triage did not finish in time
    status: IncidentStatus
    started: list[str] = Field(default_factory=list)  # agents the controller started (alert, bridge, plan)


class BriefStep(_Strict):
    n: int
    action: str
    tool: str | None = None
    status: str  # a StepStatus, or "planned" before the executor reaches it


class IncidentLiveBrief(_Strict):
    """GET /incidents/{id}/brief: the shared live picture, short enough for MIVA on the bridge to read on every
    wake. Built by code from the incident state; text fields are UNTRUSTED."""

    incident_id: str
    status: IncidentStatus
    severity: Severity | None = None
    channel: str | None = None
    summary: str
    owning_team: Team | None = None
    plan_summary: str | None = None
    plan_revision: int = 0
    plan_confidence: str | None = None
    troubleshooting: str | None = None  # TroubleshootingSection.status: findings = no plan, only what was found
    health: str | None = None  # the watcher's last check of the incident's scope: healthy | unhealthy | unknown
    mitigated_at: datetime | None = None
    relapses: int = 0
    findings: list[str] = Field(default_factory=list)  # no plan: what MIVA found so far
    not_found: list[str] = Field(default_factory=list)  # ...and what it could not find (documents, checks)
    execution: str | None = None  # ExecutionSection.status
    execution_reason: str | None = None  # why it stopped / handed back (code-built), e.g. "the approval expired"
    current_step: int | None = None
    steps: list[BriefStep] = Field(default_factory=list)
    waiting_for_approval: list[str] = Field(default_factory=list)  # actions waiting for a person, as readbacks
    bridge_url: str | None = None
    ticket_id: str | None = None
    recent: list[str] = Field(default_factory=list)  # last timeline entries "HH:MM:SS actor: event"
    opened_at: datetime | None = None
    # Why this bridge exists and why these people are on it, written by code (detection + routing policy), so MIVA
    # can tell attendees. Names and roles only, never addresses.
    why_this_call: str | None = None
    invited: list[str] = Field(default_factory=list)  # "Name (role)"


class TicketSection(_Strict):
    """Written only by the ticket desk: the ticket this incident is tracked in."""

    ticket_id: str
    system: str  # simulated | jira | servicenow
    url: str | None = None
    reused: bool = False  # an open ticket for the same issue already existed on the channel
    match_score: float | None = None  # duplicate matcher score when reused / compared
    related: list[str] = Field(default_factory=list)  # other open tickets on the channel, linked in this one
    raised_at: datetime = Field(default_factory=_now)
    reported_by: str | None = None  # transport identity of the operator who reported it


class AgentRun(_Strict):
    status: Literal["running", "done", "failed", "skipped", "timed_out"]
    started_at: datetime = Field(default_factory=_now)
    finished_at: datetime | None = None
    error: str | None = None


SectionName = Literal[
    "detection",
    "situation",
    "severity",
    "alert",
    "bridge",
    "troubleshooting",
    "execution",
    "meeting_summary",
    "scribe",
    "closure",
    "ticket",
    "watch",
    "close_review",
    "actions",
]

# The only component allowed to write each section (enforced by the state store).
SECTION_OWNERS: dict[str, str] = {
    "detection": "controller",
    "situation": "correlator",
    "severity": "controller",
    "alert": "alert_notifier",
    "bridge": "meeting_manager",
    "troubleshooting": "troubleshooting_agent",
    "execution": "executor_agent",
    "meeting_summary": "summarizer",
    "scribe": "scribe_agent",
    "closure": "controller",
    "ticket": "ticket_desk",
    "watch": "watcher",
    "close_review": "close_desk",
    "actions": "action_log",
}

SECTION_MODELS: dict[str, type[BaseModel]] = {
    "detection": DetectionSection,
    "situation": Situation,
    "severity": SeverityVerdict,
    "alert": AlertSection,
    "bridge": BridgeSection,
    "troubleshooting": TroubleshootingSection,
    "execution": ExecutionSection,
    "meeting_summary": SummarySection,
    "scribe": ScribeSection,
    "closure": ClosureSection,
    "ticket": TicketSection,
    "watch": WatchSection,
    "close_review": CloseReviewSection,
    "actions": ActionsSection,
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
    situation: Situation | None = None  # T1: where the fault is (correlator, no model)
    watch: WatchSection | None = None  # the watcher's last pass: health, recovery, relapse, ticket status
    severity: SeverityVerdict | None = None
    alert: AlertSection | None = None
    bridge: BridgeSection | None = None
    troubleshooting: TroubleshootingSection | None = None
    execution: ExecutionSection | None = None  # executor: the plan, run step by step (live)
    meeting_summary: SummarySection | None = None  # summarizer: draft -> SRE review -> approved
    scribe: ScribeSection | None = None  # scribe: runbook / alert rule / routing drafts from the approved summary
    close_review: CloseReviewSection | None = None  # close desk: MIVA asks the SRE to close or keep monitoring
    actions: ActionsSection | None = None  # action log: what people asked MIVA to do outside the plan
    closure: ClosureSection | None = None
    ticket: TicketSection | None = None  # ticket desk: the ticket this incident is tracked in
    agents: dict[str, AgentRun] = Field(default_factory=dict)
    timeline: list[TimelineEntry] = Field(default_factory=list)  # newest last, capped


class StateChange(_Strict):
    """Published on every write (fan-out to WS /events and anyone following the incident)."""

    incident_id: str
    version: int
    section: str  # a SectionName, "agents", "timeline", "status" or "opened"
    ts: datetime = Field(default_factory=_now)


__all__ = [
    "ManualAction",
    "ActionsSection",
    "WatchSection",
    "Change",
    "Situation",
    "BriefStep",
    "ExecutionSection",
    "IncidentLiveBrief",
    "IncidentReport",
    "IncidentReportOutcome",
    "StepRun",
    "StepStatus",
    "TroubleshootRequest",
    "TicketSection",
    "TroubleshootAdvice",
    "TroubleshootingFindings",
    "TroubleshootTurn",
    "DocSearchNote",
    "SummarySection",
    "PastIncident",
    "MeetingTranscript",
    "IncidentSummary",
    "ClosureSection",
    "CloseReviewSection",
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
