"""Wire models for the web consoles (apps/ui): the SRE console (`/sre/*`) and the operator console (`/operator/*`).

The UI mirrors these in `apps/ui/src/contracts.ts` (same snake_case field names). The UI's mock adapters export
sample payloads to `libs/contracts/tests/fixtures/console/`, and `tests/test_console.py` validates them here, so the
two sides cannot drift silently. Models reject unknown fields.

Text from people, logs and probes (summaries, transcript lines, chat, alarm notes) is UNTRUSTED.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .events import CloudEvent
from .incident import IncidentSummary
from .models import IncidentStatus, PendingAction, RiskTier, Severity, Team, TimelineEntry


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid")


TimeRange = Literal["1h", "24h", "7d"]

# ================================================================== SRE console


class IncidentRow(_Wire):
    """An incident as the console lists it (Classification flattened, owner resolved)."""

    id: str
    severity: Severity
    channel: str
    summary: str  # UNTRUSTED
    status: IncidentStatus
    owner: str  # person's display name, or "MIVA"
    owning_team: Team | None = None
    created_at: datetime
    resolved_at: datetime | None = None
    resolved_by_miva: bool = False


class BridgeParticipant(_Wire):
    display_name: str
    is_miva: bool = False


class LastUtterance(_Wire):
    speaker: str
    text: str  # UNTRUSTED


class Bridge(_Wire):
    """A live Meet bridge: the voice agent's MeetingStatus joined with its incident."""

    incident_id: str
    severity: Severity
    title: str  # UNTRUSTED
    meet_url: str
    started_at: datetime
    participants: list[BridgeParticipant]
    miva_state: Literal["listening", "thinking", "speaking", "away"]
    last_utterance: LastUtterance | None = None


class ActivityItem(_Wire):
    """One thing MIVA did (WS /activity/stream, GET /activity): the SRE console's live MIVA activity, per incident.

    `summary` and `detail` are built by code from ids and facts; `detail` may quote tool output (UNTRUSTED).
    An executor action waiting for a person carries its `approval` card; the item that settles it names it in
    `resolves`, so the console stops offering Approve / Reject.
    """

    id: str
    ts: datetime
    incident_id: str | None = None
    agent: str
    summary: str
    tool: str | None = None
    outcome: Literal["ok", "failed", "pending_approval", "denied", "rejected", "running", "info"]
    detail: str | None = None
    step: int | None = None  # executor: the plan step this is about
    approval: PendingApproval | None = None  # executor: the action waiting for Approve / Reject
    resolves: str | None = None  # id of the pending item this one settles


PhoneLane = Literal["direct", "kafka"]  # the edge's live stream (low latency) | the Kafka topic (every event)


class PhoneEventItem(_Wire):
    """One phone event as the listener heard it (GET /phone/events, WS /phone/events/stream).

    `event` is the edge's CloudEvent unchanged; its data may carry phone numbers (personal: the console masks them).
    `lanes` lists every lane the event arrived on, the first one first; the second copy is never recorded again.
    """

    event: CloudEvent
    lanes: list[PhoneLane]
    received_at: datetime  # when the first copy arrived
    latency_ms: int | None = None  # received_at - event.time (clock skew between the VM and the Mac included)


LaneStatus = Literal["live", "connecting", "down", "off"]


class PhoneListenerStats(_Wire):
    """The listener's view of both lanes, counted since it started."""

    started_at: datetime
    updated_at: datetime
    direct: LaneStatus
    kafka: LaneStatus
    direct_events: int = 0  # events heard first on the live stream
    kafka_events: int = 0  # events heard first on Kafka
    duplicates: int = 0  # second copies dropped (an event both lanes carried)
    gaps_open: int = 0  # missing seqs still waiting for either lane
    gaps_lost: int = 0  # missing seqs neither lane filled within the grace time
    last_event_at: datetime | None = None


class PhoneEventFeed(_Wire):
    """GET /phone/events: the newest events (newest first) and the listener's status (None: it never ran)."""

    items: list[PhoneEventItem]
    stats: PhoneListenerStats | None = None


class PhoneEventFrame(_Wire):
    """WS /phone/events/stream: `event` = a new event; `lane` = event `event_id` also arrived on `via`;
    `stats` = the listener's status changed (every frame carries the latest)."""

    type: Literal["event", "lane", "stats"]
    item: PhoneEventItem | None = None
    event_id: str | None = None
    via: PhoneLane | None = None
    stats: PhoneListenerStats | None = None


PhoneCallStatus = Literal["connecting", "talking", "waiting_owner", "owner_taking", "ended"]


class PhoneTakenMessage(_Wire):
    text: str
    caller_name: str | None = None
    callback: str | None = None
    at: datetime


class PhoneReportField(_Wire):
    id: str
    label: str
    value: str | None = None
    required: bool = False
    unclear: str | None = None  # the caller's answer that was not taken, and why


class PhoneReport(_Wire):
    """A form filled on the call (a call cue's voice, e.g. an issue report). Its fields come from a local rule."""

    form: str
    title: str
    fields: list[PhoneReportField] = Field(default_factory=list)
    submitted: bool = False


class PhoneCallView(_Wire):
    """One phone call MIVA is on (miva-wss writes it; the backend stores and streams it). `party` is the contact
    name or the number masked: the console never gets a full number."""

    session_id: str
    subject: str
    direction: Literal["outgoing", "incoming"]
    party: str
    status: PhoneCallStatus = "connecting"
    started_at: datetime
    ended_at: datetime | None = None
    purpose: str | None = None  # outgoing: what the owner asked MIVA to say
    owner_request: str | None = None  # the caller asked for the owner: why (the console shows Take / Busy)
    owner_reply: Literal["take", "busy"] | None = None
    messages: list[PhoneTakenMessage] = Field(default_factory=list)
    summary: str | None = None
    end_reason: str | None = None
    report: PhoneReport | None = None


class PhoneTranscriptLine(_Wire):
    """One turn of a call's live transcript. Sent again as it grows (same `turn`): the console replaces it."""

    session_id: str
    turn: int
    speaker: Literal["caller", "miva"]
    text: str
    at: datetime
    final: bool = False


class PhoneCallFrame(_Wire):
    """WS /phone/calls/stream (and miva-wss -> backend POST /phone/calls/frames): `call` = a call's state changed;
    `line` = a transcript turn grew."""

    type: Literal["call", "line"]
    call: PhoneCallView | None = None
    line: PhoneTranscriptLine | None = None


class PhoneCallFeed(_Wire):
    """GET /phone/calls: the latest calls (newest first) and the transcript of each, oldest turn first."""

    calls: list[PhoneCallView] = Field(default_factory=list)
    lines: list[PhoneTranscriptLine] = Field(default_factory=list)


class PhoneOwnerDecision(_Wire):
    """POST /phone/calls/{session_id}/owner-reply from the console (who decided comes from the session)."""

    decision: Literal["take", "busy"]


class PhoneBluetooth(_Wire):
    """The paired phone's Bluetooth link as the phone edge reports it."""

    paired: bool
    connected: bool
    phone_name: str | None = None  # the phone's Bluetooth name (UNTRUSTED: set on the phone)
    telephony: bool = False  # the phone's hands-free gateway is up: calls can be placed and answered


class PhoneAutoAnswer(_Wire):
    enabled: bool
    by: str | None = None  # who last changed it; None = the configured default
    at: datetime | None = None


class PhoneControls(_Wire):
    """GET /phone/controls (and the answer of each control): the phone's link and MIVA's auto-answer switch.
    A part the backend could not reach is None, with why in its `*_error`."""

    bluetooth: PhoneBluetooth | None = None
    bluetooth_error: str | None = None
    auto_answer: PhoneAutoAnswer | None = None
    auto_answer_error: str | None = None
    detail: str | None = None  # what the last control did ("connected", "already disconnected", ...)


class PhoneBluetoothAction(_Wire):
    """POST /phone/controls/bluetooth from the console (who pressed it comes from the session)."""

    action: Literal["connect", "disconnect"]


class PhoneAutoAnswerChange(_Wire):
    """POST /phone/controls/auto-answer from the console (who switched it comes from the session)."""

    enabled: bool


class ChannelHealth(_Wire):
    id: str
    name: str
    state: Literal["on_air", "degraded", "down"]
    reason: str | None = None


class Kpis(_Wire):
    open_incidents: int
    open_incidents_delta: int
    sev1_active: int
    live_bridges: int
    pending_approvals: int
    mtta_seconds: float
    mttr_seconds: float
    mttr_delta_seconds: float


class HourBucket(_Wire):
    start: datetime
    opened: int


class PendingApproval(PendingAction):
    """PendingAction plus its risk tier from policies/actions.yaml (for ranking and colour in the consoles)."""

    model_config = ConfigDict(extra="forbid")
    risk_tier: RiskTier


ActivityItem.model_rebuild()  # it names PendingApproval, defined after it


class SreSnapshot(_Wire):
    """GET /sre/overview?range=1h|24h|7d"""

    generated_at: datetime
    range: TimeRange
    kill_switch_armed: bool
    kpis: Kpis
    bridges: list[Bridge]
    incidents: list[IncidentRow]
    activity: list[ActivityItem]
    approvals: list[PendingApproval]
    channels: list[ChannelHealth]
    opened_per_hour: list[HourBucket]


class ConsoleEvent(_Wire):
    """Frame on WS /events. Consoles refetch their snapshot when one arrives."""

    type: Literal[
        "incident", "activity", "approval", "bridge", "channel", "kill_switch", "summary", "conversation", "triage"
    ]
    incident_id: str | None = None
    ts: datetime


class AlertEvent(_Wire):
    """Frame on WS /events when an incident needs people now. SEV1: critical (red glow + sound), SEV2: warning.

    The console acknowledges with POST /sre/alerts/{incident_id}/ack (who acknowledged comes from the session).
    """

    type: Literal["alert"]
    incident_id: str
    level: Literal["critical", "warning"]
    severity: Severity
    channel: str | None = None
    summary: str  # UNTRUSTED
    sound: bool
    ts: datetime


class ApprovalDecision(_Wire):
    """Body of POST /sre/approvals/{token} and /operator/approvals/{token}. The approver comes from the session."""

    approved: bool


# ------------------------------------------------------------------ triage notices (duplicate check + watcher)
TriageAction = Literal["raise_ticket", "same", "new", "dismiss"]


class TriageMatch(_Wire):
    """An open incident a new alarm was compared with."""

    incident_id: str
    ticket_id: str | None = None
    channel: str | None = None
    severity: Severity | None = None
    summary: str  # UNTRUSTED (the incident's one-line summary)
    score: float  # 0..1: how sure MIVA is that the new alarm is this incident's fault
    source: Literal["exact", "same_component", "cross_encoder", "jev", "rules"]
    reasons: list[str] = Field(default_factory=list)  # code-built


class TriageNotice(_Wire):
    """GET /sre/triage: what MIVA decided about an alarm it detected (or saw on an open incident), for the SRE console.

    kind: ignored (a duplicate: attached to an open incident; the SRE can still raise a ticket), opened (a new
    incident + ticket), ambiguous (MIVA asks; `default_action` happens at `default_at` if nobody answers),
    mitigated / relapsed / escalated / ticket_closed (the watcher)."""

    id: str
    kind: Literal["ignored", "opened", "ambiguous", "mitigated", "relapsed", "escalated", "ticket_closed"]
    status: Literal["open", "resolved"]
    created_at: datetime
    updated_at: datetime
    detector: str | None = None  # the detection rule that raised the alarm
    channel: str | None = None
    side: Literal["A", "B"] | None = None
    severity: Severity | None = None  # the alarm's severity floor (or the incident's severity)
    summary: str  # UNTRUSTED (the alarm's / incident's one-line summary)
    incident_id: str | None = None  # the incident the alarm joined or opened (or the watcher's incident)
    ticket_id: str | None = None
    match: TriageMatch | None = None  # the best open incident it matched
    candidates: list[TriageMatch] = Field(default_factory=list)
    confidence: float | None = None
    reasons: list[str] = Field(default_factory=list)
    count: int = 1  # repeats folded into this notice
    actions: list[TriageAction] = Field(default_factory=list)  # buttons the console shows
    default_action: TriageAction | None = None  # ambiguous: what happens at `default_at` if nobody answers
    default_at: datetime | None = None
    decision: TriageAction | None = None
    decided_by: str | None = None  # transport identity (the console seat), never from the page
    decided_at: datetime | None = None
    outcome: str | None = None  # what the decision did, e.g. "opened INC-… and ticket T-…"
    reverted_by: str | None = None  # a person undid the decision (once; a reverted notice cannot be reverted again)


class TriageDecision(_Wire):
    """Body of POST /sre/triage/{id}: the SRE's answer (who answered comes from the session)."""

    action: TriageAction


class DismissAllResult(_Wire):
    """POST /sre/triage/dismiss-all: every open notice settled the way MIVA decided it (an ambiguous one takes its
    default answer, any other is dismissed, keeping what MIVA did). Each settled notice is in the person's history."""

    decided: list[TriageNotice] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)  # notice ids that could not be settled (already resolved, ...)


UserActivityKind = Literal["triage_decision", "triage_revert", "approval"]


class UserActivity(_Wire):
    """GET /me/history: one thing the signed-in person did on the console (newest first). Built by code from the
    decision; `summary` may quote an alarm summary (UNTRUSTED). `revertible`: the console offers Revert
    (POST /sre/triage/{notice_id}/revert); otherwise it offers to ask MIVA."""

    id: str
    ts: datetime
    kind: UserActivityKind
    summary: str
    action: str | None = None  # the triage action or "approved" / "rejected"
    via: Literal["button", "dismiss_all", "revert"] = "button"
    notice_id: str | None = None
    incident_id: str | None = None
    tool: str | None = None  # approvals: the action's tool
    revertible: bool = False
    reverted_at: datetime | None = None


# ------------------------------------------------------------------ learning loop (meeting summaries, closing)
class SummaryForReview(_Wire):
    """GET /sre/summaries: a meeting summary the summarizer drafted, waiting for an SRE to read, edit and approve."""

    incident_id: str
    severity: Severity | None = None
    channel: str | None = None
    issue: str  # UNTRUSTED (the detector's one-line summary)
    source: Literal["model", "template", "review"]
    draft: IncidentSummary  # UNTRUSTED (model-written) until approved
    utterances: int  # transcript lines it was drafted from
    drafted_at: datetime


class SummaryDecision(_Wire):
    """Body of POST /sre/summaries/{incident_id}: the summary being approved, as drafted or as edited.

    The reviewer comes from the session, never from this body.
    """

    summary: IncidentSummary


class CloseIncidentRequest(_Wire):
    """Body of POST /incidents/{incident_id}/close. Who closed it comes from the session."""

    resolution_note: Annotated[str | None, Field(max_length=1000)] = None


class CloseReviewItem(_Wire):
    """GET /sre/close-reviews: an incident MIVA asks the SRE to close (pending) or one kept under monitoring.

    `details` is what the SRE edits: the meeting summary's draft when there was a bridge (`source` meeting), else a
    draft code built from the incident (`source` incident). UNTRUSTED until the SRE closes with it."""

    incident_id: str
    status: Literal["pending", "monitoring"]
    severity: Severity | None = None
    channel: str | None = None
    issue: str  # UNTRUSTED (the detector's one-line summary)
    ticket_id: str | None = None
    source: Literal["meeting", "incident"]
    details: IncidentSummary
    fix: list[Annotated[str, Field(max_length=300)]] = Field(default_factory=list, max_length=12)
    mitigated_at: datetime | None = None
    opened_at: datetime
    decided_by: str | None = None  # who chose Monitor
    on_bridge: bool = False  # MIVA is still in the call: Close waits for the meeting summary (written when she leaves)


class CloseDecision(_Wire):
    """Body of POST /sre/close-reviews/{incident_id}: Close (incident + ticket) or Monitor (keep it open, watched),
    with the details as the SRE left them. Who decided comes from the session, never from this body."""

    action: Literal["close", "monitor"]
    details: IncidentSummary


class CloseOutcome(_Wire):
    """What happened on a close review decision (or on MIVA closing an incident for the SRE)."""

    incident_id: str
    action: Literal["close", "monitor"]
    status: str  # the incident's status after it (closed / mitigated)
    ticket_id: str | None = None
    ticket_closed: bool = False
    learned: bool = False
    detail: str = ""


class MivaCloseRequest(_Wire):
    """POST /incidents/{incident_id}/close-via-miva (MCP `close_incident`, SRE console agent, approved on the console):
    close an incident with the details as they stand. `requested_by` is the console seat, filled by code."""

    requested_by: Annotated[str, Field(min_length=1, max_length=120)]
    note: Annotated[str | None, Field(max_length=600)] = None  # what the SRE said about the fix (their words)


class CloseReviewRequest(_Wire):
    """POST /incidents/{incident_id}/close-review (MCP `request_close`: MIVA on the bridge, when a person there asks
    to close the incident): opens the close review card on the SRE console, where the SRE chooses Close or Monitor.
    Nothing is closed here. `requested_by` is the calling agent's endpoint, filled by the MCP server."""

    requested_by: Annotated[str, Field(min_length=1, max_length=120)]


class CloseReviewRequestOutcome(_Wire):
    incident_id: str
    outcome: Literal["opened", "already_open", "closed", "unknown"]
    on_bridge: bool = False  # Close waits until MIVA leaves the bridge and writes the meeting summary
    detail: str = ""  # code-built: what happens next


class ResumePlanRequest(_Wire):
    """POST /incidents/{incident_id}/execution/resume (MCP `resume_plan`: MIVA on the bridge or the SRE console agent,
    on a person's request): ask again for the step whose approval expired or was rejected. `requested_by` is the
    calling agent's endpoint, filled by the MCP server, never by a model."""

    requested_by: Annotated[str, Field(min_length=1, max_length=120)]


class ResumePlanOutcome(_Wire):
    incident_id: str
    outcome: Literal["started", "running", "closed", "nothing_stopped", "limit", "unavailable", "unknown"]
    detail: str = ""  # code-built: what happens next, or why not


class RestartRequest(_Wire):
    """POST /incidents/{incident_id}/execution/restart (MCP `request_restart`: MIVA on the bridge, when a person asks
    her to restart a system). The backend posts it as the incident's next plan revision, on the incident's own
    channel; the restart waits for a person's Approve on the SRE console like any plan step. `requested_by` is the
    calling agent's endpoint, filled by the MCP server, never by a model."""

    system: Literal["source", "playout", "frame_sync", "audio", "encoder", "probe", "link"]
    requested_by: Annotated[str, Field(min_length=1, max_length=120)]


class RestartOutcome(_Wire):
    incident_id: str
    outcome: Literal["started", "running", "closed", "unavailable", "unknown"]
    detail: str = ""  # code-built: what happens next, or why not


class ActionRecord(_Wire):
    """POST /incidents/actions (MCP server, after an action a person approved for MIVA on the SRE console or the
    bridge): put it on the incident it was for. `incident_hint` is the caller's incident id (on a bridge: the
    bridge's incident; on a console: the seat, so the channel's open incident is used)."""

    incident_hint: Annotated[str, Field(min_length=1, max_length=120)]
    tool: Annotated[str, Field(min_length=1, max_length=80)]
    args: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    agent: Annotated[str, Field(min_length=1, max_length=40)]
    approved_by: Annotated[str | None, Field(max_length=200)] = None
    ok: bool = True
    result: Annotated[str | None, Field(max_length=300)] = None


class ActionRecorded(_Wire):
    incident_id: str | None  # None: no open incident on that channel (nothing recorded)
    recorded: bool


# ------------------------------------------------------------------ custom widgets
class WidgetFilter(_Wire):
    severity: list[Severity] | None = None
    status: list[IncidentStatus] | None = None
    channel: list[str] | None = None
    window: TimeRange


class WidgetSpec(_Wire):
    """A widget MIVA drafts in chat. Data, never code: the console evaluates it with a fixed set of filters."""

    id: Annotated[str, Field(pattern=r"^[\w-]{1,64}$")]
    title: Annotated[str, Field(max_length=120)]
    source: Literal["incidents"]
    filter: WidgetFilter
    group_by: Literal["channel", "severity", "status", "owner"]
    viz: Literal["bars", "table", "stat"]


# ================================================================== chat (both consoles)


class ChatTurn(_Wire):
    role: Literal["user", "miva"]
    text: str


class ChatContext(_Wire):
    """What the person is looking at; lets MIVA resolve "this source". Never grants anything."""

    console: Literal["sre", "operator"]
    source_id: str | None = None
    incident_id: str | None = None


class ChatRequest(_Wire):
    """POST /sre/chat and /operator/chat (reply: text/event-stream of ChatEvent)."""

    history: Annotated[list[ChatTurn], Field(max_length=40)]
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    context: ChatContext | None = None


class ChatText(_Wire):
    type: Literal["text"]
    delta: str


class ChatWidget(_Wire):
    type: Literal["widget"]
    spec: WidgetSpec


class ChatError(_Wire):
    type: Literal["error"]
    message: str


class ChatDone(_Wire):
    type: Literal["done"]


ChatEvent = Annotated[ChatText | ChatWidget | ChatError | ChatDone, Field(discriminator="type")]

# ================================================================== operator console

AlarmKind = Literal["black", "freeze", "silence", "loudness", "lipsync", "subtitles", "no_signal", "macroblocking"]


class SourceAlarm(_Wire):
    kind: AlarmKind
    severity: Literal["warning", "critical"]
    since: datetime
    value: str | None = None  # "+180 ms", "-14 LUFS"
    incident_id: str | None = None
    miva_note: str | None = None


class SourceMetrics(_Wire):
    loudness_lufs: float | None = None
    audio_dbfs: tuple[float, float] | None = None  # L, R peak
    lipsync_ms: float | None = None  # + = audio late
    video_format: str | None = None
    encoder: str | None = None
    timecode: str | None = None


class SourceState(_Wire):
    """One multiviewer input (a channel's A/B playout, a contribution feed, a studio) with its alarms and meters."""

    id: str
    channel: str | None = None
    name: str
    side: Literal["A", "B"] | None = None
    role: Literal["playout", "backup", "contribution", "studio"]
    group: str
    on_air: bool
    status: Literal["ok", "warning", "critical", "idle"]
    alarms: list[SourceAlarm]
    metrics: SourceMetrics
    thumbnail_url: str | None = None
    stream_url: str | None = None  # live low-res picture + sound (HLS) from the multiviewer, when it has one
    updated_at: datetime


class WallCell(_Wire):
    source_id: str
    x: Annotated[int, Field(ge=0)]
    y: Annotated[int, Field(ge=0)]
    w: Annotated[int, Field(ge=1)] = 1
    h: Annotated[int, Field(ge=1)] = 1


class WallLayout(_Wire):
    """The multiviewer's layout, mirrored so the console matches the physical wall."""

    id: str
    name: str
    multiviewer_id: str
    columns: Annotated[int, Field(ge=1, le=12)]
    rows: Annotated[int, Field(ge=1, le=12)]
    cells: list[WallCell]


class MultiviewerLink(_Wire):
    id: str
    name: str
    status: Literal["live", "stale", "offline"]
    synced_at: datetime


class Seat(_Wire):
    """The signed-in desk, derived by the backend from the session."""

    seat_id: str
    room: str
    desk: str
    display_name: str
    role: str | None = None


class LayoutRef(_Wire):
    id: str
    name: str


class OperatorSnapshot(_Wire):
    """GET /operator/overview?layout=<id>"""

    generated_at: datetime
    seat: Seat
    multiviewer: MultiviewerLink
    layout: WallLayout
    layouts: list[LayoutRef]
    kill_switch_armed: bool
    approvals: list[PendingApproval]
    bridges: list[Bridge]


class MetricSeries(_Wire):
    source_id: str
    metric: Literal["lipsync_ms", "loudness_lufs"]
    unit: str
    points: list[tuple[datetime, float]]


class SourceDetail(_Wire):
    """GET /operator/sources/{id}"""

    source_id: str
    pair_id: str | None = None
    incident_id: str | None = None
    history: list[MetricSeries]
    timeline: list[TimelineEntry]


class SourceStreamFrame(_Wire):
    """Frame on WS /operator/sources/stream: changed sources only."""

    type: Literal["sources"]
    sources: list[SourceState]


# ================================================================== UI logs

LogLevel = Literal["debug", "info", "warn", "error"]
LogValue = str | int | float | bool | None


class UiLogRecord(_Wire):
    """One structured log line from a console. Same correlation keys as the services' JSON logs.

    `fields` carries counts, ids and timings only: the UI never logs chat text, transcripts or alarm notes.
    """

    ts: datetime
    level: LogLevel
    service: Literal["ui"]
    event: Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_.]*$")]
    session_id: Annotated[str, Field(max_length=80)]
    console: Literal["sre", "operator"] | None = None
    trace_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")] | None = None
    incident_id: str | None = None
    source_id: str | None = None
    fields: Annotated[dict[Annotated[str, Field(max_length=60)], LogValue], Field(max_length=40)] = {}


class UiLogBatch(_Wire):
    """POST /ui/logs: the browser's buffered log lines (fire and forget; 202)."""

    records: Annotated[list[UiLogRecord], Field(min_length=1, max_length=200)]
    dropped: Annotated[int, Field(ge=0)] = 0  # lines the browser dropped because its buffer was full
