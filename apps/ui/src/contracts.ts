/**
 * TypeScript mirror of the wire models the UI exchanges with MIVA's services.
 *
 * The source of truth is `libs/contracts/miva_contracts/models.py` (Pydantic). The first block mirrors models that
 * exist there today; the "SRE console" block is the shape the backend's `/sre/*` routes must return. When those
 * routes are built, add the matching Pydantic models to `libs/contracts` and keep this file in step with them.
 * Field names stay snake_case so JSON maps 1:1 with no translation layer.
 *
 * Text that came from people or logs (summaries, transcript lines, chat) is UNTRUSTED: render it as text, never HTML.
 */

// ------------------------------------------------------------------ mirrors of miva_contracts.models
export type Severity = "SEV1" | "SEV2" | "SEV3" | "SEV4";
export type RiskTier = "read_only" | "low" | "medium" | "high" | "forbidden";
export type IncidentStatus =
  | "detected"
  | "confirming"
  | "triaged"
  | "planning"
  | "executing"
  | "escalated"
  | "mitigated"
  | "review"
  | "closed";
export type Team = "video_engineering" | "playout_sre" | "monitoring_management" | "control_room";
export type SpeakerTrust = "high" | "medium" | "low" | "unknown";

export interface Classification {
  label: string;
  confidence: number;
  model: string;
}

export interface TimelineEntry {
  ts: string;
  actor: string;
  event: string;
}

export interface Incident {
  id: string;
  created_at: string;
  status: IncidentStatus;
  channel: string | null;
  summary: string; // UNTRUSTED
  severity: Classification | null;
  fault_domain: Classification | null;
  owning_team: Team | null;
  signal_ids: string[];
  meet_uri: string | null;
  timeline: TimelineEntry[];
}

export interface ActionRequest {
  incident_id: string;
  tool: string;
  args: Record<string, unknown>;
  requested_by: string;
}

export interface PendingAction {
  token: string;
  request: ActionRequest;
  readback: string;
  approver_roles: string[];
  expires_at: string;
  risk_tier?: RiskTier | null; // from policies/actions.yaml
}

export interface Speaker {
  speaker_id: string;
  display_name: string;
  role: string | null;
  email: string | null;
  trust: SpeakerTrust;
}

export interface Utterance {
  id: string;
  ts: string;
  speaker: Speaker;
  text: string; // UNTRUSTED
  source: "console" | "meet" | "miva";
  session_id: string | null;
  incident_id: string | null;
  is_final: boolean;
}

// ------------------------------------------------------------------ SRE console (backend /sre/*)
/** PendingAction plus the risk tier from policies/actions.yaml, so the console can rank and colour it. */
export interface PendingApproval extends PendingAction {
  risk_tier: RiskTier;
}

/** Incident as the console lists it: the backend flattens Classification and adds owner/age fields. */
export interface IncidentRow {
  id: string;
  severity: Severity;
  channel: string;
  summary: string; // UNTRUSTED
  status: IncidentStatus;
  owner: string; // person's display name, or "MIVA"
  owning_team: Team | null;
  created_at: string;
  resolved_at: string | null;
  resolved_by_miva: boolean;
}

export interface BridgeParticipant {
  display_name: string;
  is_miva: boolean;
}

/** A live Meet bridge (from the voice agent's MeetingStatus + the incident). */
export interface Bridge {
  incident_id: string;
  severity: Severity;
  title: string; // UNTRUSTED
  meet_url: string;
  started_at: string;
  participants: BridgeParticipant[];
  miva_state: "listening" | "thinking" | "speaking" | "away";
  last_utterance: { speaker: string; text: string } | null; // UNTRUSTED
}

/** An agent's code name (troubleshooting_agent, executor_agent, meeting_manager, voice_agent, ...) or miva_system. */
export type AgentName = string;

/**
 * One thing MIVA did (backend WS /activity/stream, GET /activity): the live MIVA activity, per incident. An executor
 * action waiting for a person carries its `approval` card; the item that settles it names it in `resolves`.
 * `detail` may quote tool output: UNTRUSTED, rendered as text.
 */
export interface ActivityItem {
  id: string;
  ts: string;
  incident_id: string | null;
  agent: AgentName;
  summary: string;
  tool: string | null;
  outcome: "ok" | "failed" | "pending_approval" | "denied" | "rejected" | "running" | "info";
  detail: string | null;
  step?: number | null;
  approval?: PendingApproval | null;
  resolves?: string | null;
}

export type ChannelState = "on_air" | "degraded" | "down";

export interface ChannelHealth {
  id: string; // "CH-04"
  name: string;
  state: ChannelState;
  reason: string | null;
}

export interface Kpis {
  open_incidents: number;
  open_incidents_delta: number; // change vs 6 h ago
  sev1_active: number;
  live_bridges: number;
  pending_approvals: number;
  mtta_seconds: number; // median, window
  mttr_seconds: number; // median, window
  mttr_delta_seconds: number; // vs previous window
}

export interface HourBucket {
  start: string; // hour start, ISO
  opened: number;
}

export type TimeRange = "1h" | "24h" | "7d";

/** Everything the overview needs in one call: GET /sre/overview?range=24h */
export interface SreSnapshot {
  generated_at: string;
  range: TimeRange;
  kill_switch_armed: boolean;
  kpis: Kpis;
  bridges: Bridge[];
  incidents: IncidentRow[];
  activity: ActivityItem[];
  approvals: PendingApproval[];
  channels: ChannelHealth[];
  opened_per_hour: HourBucket[];
}

/** Pushed on the backend WS /events. The console refetches the snapshot on any of these. */
export interface ConsoleEvent {
  type: "incident" | "activity" | "approval" | "bridge" | "channel" | "kill_switch" | "summary" | "conversation" | "triage";
  incident_id: string | null;
  ts: string;
}

/**
 * WS /events when an incident needs people now. critical (SEV1): red glow + sound until acknowledged;
 * warning (SEV2): amber glow, no sound. Acknowledge: POST /sre/alerts/{incident_id}/ack.
 */
export interface AlertEvent {
  type: "alert";
  incident_id: string;
  level: "critical" | "warning";
  severity: Severity;
  channel: string | null;
  summary: string; // UNTRUSTED
  sound: boolean;
  ts: string;
}

/** Everything that arrives on WS /events. */
export type ConsoleFrame = ConsoleEvent | AlertEvent;

// ------------------------------------------------------------------ learning loop (meeting summaries)
/** The incident summary the summarizer drafts from the bridge call; the SRE edits and approves it. */
export interface IncidentSummary {
  headline: string; // 1..160
  what_happened: string; // 1..1500
  impact: string; // ..500
  root_cause: string | null; // ..600; null = not established on the call
  resolution: string | null; // ..600
  what_worked: string[]; // up to 8 lines of ..300
  follow_ups: string[]; // up to 10 lines of ..300
}

/** GET /sre/summaries: a draft waiting for review. Model-written text is UNTRUSTED until approved. */
export interface SummaryForReview {
  incident_id: string;
  severity: Severity | null;
  channel: string | null;
  issue: string; // UNTRUSTED
  source: "model" | "template" | "review"; // template = no model was available; review = written in a close review
  draft: IncidentSummary;
  utterances: number;
  drafted_at: string;
}

// ------------------------------------------------------------------ close review (after a fix holds)
/**
 * GET /sre/close-reviews: an incident MIVA asks the SRE to close (pending) or one kept under monitoring.
 * `details` is the meeting summary's draft when there was a bridge (source "meeting"), else a draft MIVA built from
 * the incident (source "incident"). UNTRUSTED until the SRE closes with it: rendered as form values only.
 */
export interface CloseReviewItem {
  incident_id: string;
  status: "pending" | "monitoring";
  severity: Severity | null;
  channel: string | null;
  issue: string; // UNTRUSTED
  ticket_id: string | null;
  source: "meeting" | "incident";
  details: IncidentSummary;
  fix: string[]; // what was done, step by step (code-built)
  mitigated_at: string | null;
  opened_at: string;
  decided_by: string | null; // who chose Monitor
  on_bridge: boolean; // MIVA still in the call: Close waits for the meeting summary
}

export type CloseAction = "close" | "monitor";

/** Body of POST /sre/close-reviews/{incident_id}. Who decided comes from the session. */
export interface CloseDecision {
  action: CloseAction;
  details: IncidentSummary;
}

export interface CloseOutcome {
  incident_id: string;
  action: CloseAction;
  status: string;
  ticket_id: string | null;
  ticket_closed: boolean;
  learned: boolean;
  detail: string;
}

// ------------------------------------------------------------------ triage notices (duplicate check + watcher)
export type TriageAction = "raise_ticket" | "same" | "new" | "dismiss";

/** An open incident a new alarm was compared with. */
export interface TriageMatch {
  incident_id: string;
  ticket_id: string | null;
  channel: string | null;
  severity: Severity | null;
  summary: string; // UNTRUSTED
  score: number; // 0..1
  source: "exact" | "same_component" | "cross_encoder" | "jev" | "rules";
  reasons: string[];
}

/** GET /sre/triage: what MIVA decided about an alarm it detected, or saw on an open incident (the watcher). */
export interface TriageNotice {
  id: string;
  kind: "ignored" | "opened" | "ambiguous" | "mitigated" | "relapsed" | "escalated" | "ticket_closed";
  status: "open" | "resolved";
  created_at: string;
  updated_at: string;
  detector: string | null;
  channel: string | null;
  side: "A" | "B" | null;
  severity: Severity | null;
  summary: string; // UNTRUSTED
  incident_id: string | null;
  ticket_id: string | null;
  match: TriageMatch | null;
  candidates: TriageMatch[];
  confidence: number | null;
  reasons: string[];
  count: number;
  actions: TriageAction[];
  default_action: TriageAction | null;
  default_at: string | null;
  decision: TriageAction | null;
  decided_by: string | null;
  decided_at: string | null;
  outcome: string | null;
  reverted_by: string | null; // a person undid the decision (once)
}

/** POST /sre/triage/dismiss-all: every open notice settled the way MIVA decided it (ambiguous: its default). */
export interface DismissAllResult {
  decided: TriageNotice[];
  skipped: string[];
}

/** GET /me/history: what the signed-in person did on the console, newest first. */
export interface UserActivity {
  id: string;
  ts: string;
  kind: "triage_decision" | "triage_revert" | "approval";
  summary: string; // may quote an alarm summary (UNTRUSTED)
  action: string | null;
  via: "button" | "dismiss_all" | "revert";
  notice_id: string | null;
  incident_id: string | null;
  tool: string | null;
  revertible: boolean; // POST /sre/triage/{notice_id}/revert; otherwise the console offers "Ask MIVA"
  reverted_at: string | null;
}

/** POST /sre/triage/{id}: the SRE's button. Who decided comes from the session. */
export interface TriageDecision {
  action: TriageAction;
}

/** POST /sre/summaries/{incident_id}: the summary being approved, as drafted or as edited. Reviewer = session. */
export interface SummaryDecision {
  summary: IncidentSummary;
}

// ------------------------------------------------------------------ custom widgets
/**
 * A widget MIVA drafts from a chat request. It is DATA, never code: the console evaluates it with a fixed set of
 * filters and charts (see `sre/widgets/customQuery.ts`), so model output can never run anything in the browser.
 */
export interface WidgetSpec {
  id: string;
  title: string;
  source: "incidents";
  filter: { severity?: Severity[]; status?: IncidentStatus[]; channel?: string[]; window: TimeRange };
  group_by: "channel" | "severity" | "status" | "owner";
  viz: "bars" | "table" | "stat";
}

// ------------------------------------------------------------------ chat with MIVA
export interface ChatTurn {
  role: "user" | "miva";
  text: string;
}

/** What the person is looking at when they ask; MIVA uses it to resolve "this source" / "this incident". */
export interface ChatContext {
  console: "sre" | "operator";
  source_id?: string;
  incident_id?: string;
}

/** Streamed reply to POST /sre/chat and /operator/chat (server-sent events, one JSON object per `data:` line). */
export type ChatEvent =
  | { type: "text"; delta: string }
  | { type: "widget"; spec: WidgetSpec }
  | { type: "error"; message: string }
  | { type: "done" };

// ------------------------------------------------------------------ operator console (backend /operator/*)
/** What a source is in the estate. */
export type SourceRole = "playout" | "backup" | "contribution" | "studio";

/** Alarms a multiviewer / probe raises on a source. */
export type AlarmKind = "black" | "freeze" | "silence" | "loudness" | "lipsync" | "subtitles" | "no_signal" | "macroblocking";

export interface SourceAlarm {
  kind: AlarmKind;
  severity: "warning" | "critical";
  since: string;
  value: string | null; // "+180 ms", "-14 LUFS"
  incident_id: string | null; // set when MIVA has opened / attached an incident
  miva_note: string | null; // what MIVA is doing about it
}

export interface SourceMetrics {
  loudness_lufs: number | null;
  audio_dbfs: [number, number] | null; // L, R peak
  lipsync_ms: number | null; // + = audio late
  video_format: string | null; // "1080i50"
  encoder: string | null;
  timecode: string | null;
}

/**
 * One input on the multiviewer wall (a channel's A or B playout, a contribution feed, a studio).
 * Comes from the SourceFeed (the backend's multiviewer + probe adapters), at a few updates per second.
 */
export interface SourceState {
  id: string; // "CH-04-A"
  channel: string | null; // "CH-04"
  name: string; // "Sports"
  side: "A" | "B" | null;
  role: SourceRole;
  group: string; // list heading, e.g. "Playout A"
  on_air: boolean; // tally: this source is what viewers see
  status: "ok" | "warning" | "critical" | "idle";
  alarms: SourceAlarm[];
  metrics: SourceMetrics;
  thumbnail_url: string | null; // low-rate still from the multiviewer tile
  stream_url?: string | null; // live low-res picture + sound (HLS) from the multiviewer, when it has one
  updated_at: string;
}

/** A tile on the wall: grid position in cells. */
export interface WallCell {
  source_id: string;
  x: number;
  y: number;
  w: number;
  h: number;
}

/** The multiviewer's layout, mirrored so the console matches the physical wall. */
export interface WallLayout {
  id: string;
  name: string;
  multiviewer_id: string;
  columns: number;
  rows: number;
  cells: WallCell[];
}

export interface MultiviewerLink {
  id: string;
  name: string;
  status: "live" | "stale" | "offline";
  synced_at: string;
}

/** The signed-in desk. The backend derives it from the session; the UI only displays it. */
export interface Seat {
  seat_id: string;
  room: string;
  desk: string;
  display_name: string;
  role: string | null; // e.g. "playout_lead": decides which approvals this desk can give
}

/** GET /operator/overview?layout=<id> */
export interface OperatorSnapshot {
  generated_at: string;
  seat: Seat;
  multiviewer: MultiviewerLink;
  layout: WallLayout;
  layouts: { id: string; name: string }[];
  kill_switch_armed: boolean;
  approvals: PendingApproval[];
  bridges: Bridge[];
}

export interface MetricSeries {
  source_id: string;
  metric: "lipsync_ms" | "loudness_lufs";
  unit: string;
  points: [string, number][]; // [ts, value]
}

/** GET /operator/sources/{id}: everything the source detail screen shows. */
export interface SourceDetail {
  source_id: string;
  pair_id: string | null; // the other side (A <-> B) of the same channel
  incident_id: string | null;
  history: MetricSeries[];
  timeline: TimelineEntry[];
}

/** Frames on WS /operator/sources/stream. */
export interface SourceStreamFrame {
  type: "sources";
  sources: SourceState[]; // changed sources only
}

// ================================================================== UI logs
export type LogLevel = "debug" | "info" | "warn" | "error";
export type LogValue = string | number | boolean | null;

/** One structured log line (same correlation keys as the services' JSON logs). Counts, ids, timings only. */
export interface UiLogRecord {
  ts: string;
  level: LogLevel;
  service: "ui";
  event: string; // lower_snake.dotted, e.g. "chat.sent"
  session_id: string;
  console: "sre" | "operator" | null;
  trace_id: string | null; // 32 hex, when the line belongs to one backend request
  incident_id: string | null;
  source_id: string | null;
  fields: Record<string, LogValue>;
}

/** POST /ui/logs */
export interface UiLogBatch {
  records: UiLogRecord[];
  dropped: number;
}

// ================================================================== console voice (WS /voice/{session})
// Mirrors libs/contracts/miva_contracts/voice.py and operator.py. Audio is binary (PCM16: 16 kHz up, 24 kHz down).

/** An alarm as this console shows it. Sent to MIVA as context; MIVA treats it as data. */
export interface ConsoleAlarm {
  source_id: string;
  channel?: string | null;
  side?: "A" | "B" | null;
  kind: string;
  severity: "warning" | "critical";
  since?: string | null;
  value?: string | null;
  on_air?: boolean | null; // the source's tally (what viewers see)
}

/** browser -> voice agent: what the person is looking at. Pointers and on-screen alarms; never grants anything. */
export interface VoiceContextFrame {
  type: "context";
  console: "sre" | "operator";
  source_id?: string | null;
  incident_id?: string | null;
  channels?: string[]; // channels on this console (the wall)
  alarms?: ConsoleAlarm[]; // at most 20
  widgets?: string[]; // the SRE dashboard's widgets (the context engine inserts what they show)
  range?: TimeRange | null; // the SRE dashboard's time range
}

export type FormField = "channel" | "side" | "symptom" | "started" | "on_air" | "viewer_impact" | "tried" | "programme";

/** The ticket form MIVA fills in by asking the operator (code-checked in the voice agent). */
export interface TicketFormView {
  status: "filling" | "confirming" | "sending" | "sent" | "cancelled" | "failed";
  values: Partial<Record<FormField, string>>;
  missing: FormField[];
  readback: string | null;
  error: string | null;
}

/** POST /operator/reports result, as MIVA reads it back. */
export interface ReportOutcome {
  incident_id: string;
  merged: boolean;
  severity: Severity | null;
  ticket_id: string;
  ticket_url: string | null;
  ticket_reused: boolean; // same issue as an open ticket: no new ticket
  related_tickets: string[]; // other open tickets on the channel, linked in the new one
  match_score: number | null;
}

/** browser -> voice agent frames besides audio. */
export type VoiceOutFrame =
  | VoiceContextFrame
  | { type: "stop" }
  | { type: "confirm"; accept: boolean } // Send / Cancel on the form card
  | { type: "form_edit"; field: FormField; value: string }
  | { type: "approval_decision"; token: string; approved: boolean }; // Approve / Reject on the approval card

/** voice agent -> browser frames besides audio. */
export type VoiceInFrame =
  | { type: "state"; state: "listening" | "thinking" | "speaking" }
  | { type: "interrupted" }
  | { type: "transcript"; role: "user" | "miva"; text: string; final: boolean }
  | { type: "form"; form: TicketFormView }
  | { type: "ticket"; outcome: ReportOutcome }
  | { type: "approval"; approval: PendingAction } // an action MIVA asked for waits for approval on the console
  | VoiceApprovalResult;

/** What happened to an approval card. */
export interface VoiceApprovalResult {
  type: "approval_result";
  token: string;
  status: "done" | "failed" | "rejected" | "expired";
  tool: string;
  detail: string;
}

// ------------------------------------------------------------------ console chat conversations
// Backend /conversations (libs/contracts miva_contracts/conversations.py) and the voice agent's chat socket
// WS /chat/{conversation_id | "new"} (miva_contracts/chat.py). Turn text, descriptions and titles are UNTRUSTED.
export type ConsoleKind = "operator" | "sre";

export interface ConversationTurn {
  role: "user" | "miva" | "tool" | "note"; // tool: which tool ran (text = status); note: MIVA's own status note
  text: string;
  at: string;
  tool: string | null;
}

/** One conversation as the console's conversations widget lists it. */
export interface ConversationInfo {
  conversation_id: string; // "CONV-<12 hex>"
  console: ConsoleKind;
  seat: string;
  title: string;
  title_by_user: boolean;
  status: "open" | "closed";
  description: string | null; // written by the compaction agent when the chat closes
  turns: number;
  compacted_through: number;
  compactions: number;
  created_at: string;
  updated_at: string;
  compacted_at: string | null;
  closed_at: string | null;
}

/** browser -> voice agent on WS /chat. */
export type ChatOutFrame =
  | VoiceContextFrame
  | { type: "message"; text: string } // at most 4000 characters
  | { type: "close" } // the person closed the conversation: compact it and describe it
  | { type: "confirm"; accept: boolean }
  | { type: "form_edit"; field: FormField; value: string }
  | { type: "approval_decision"; token: string; approved: boolean };

/** voice agent -> browser on WS /chat: the voice frames (MIVA's replies are `transcript` frames) plus the header. */
export type ChatInFrame = VoiceInFrame | { type: "conversation"; info: ConversationInfo; turns: ConversationTurn[] };

// ------------------------------------------------------------------ sign-in and users (miva_contracts/auth.py)
export type UserRole = "admin" | "sre" | "operator";
export type ConsoleName = "operator" | "sre" | "admin";
export type ConsoleAccess = "full" | "read" | "none";

export interface UserProfile {
  id: string;
  username: string;
  display_name: string;
  role: UserRole;
  email: string | null;
  provider: "local" | "sso";
  disabled: boolean;
  created_at: string;
  updated_at: string;
  last_login_at: string | null;
}

/** GET /auth/me, POST /auth/login. */
export interface SessionInfo {
  user: UserProfile;
  consoles: Record<ConsoleName, ConsoleAccess>;
  permissions: string[];
  csrf_token: string;
  expires_at: string;
  default_password: boolean;
}

/** GET /auth/config: what the sign-in page offers. */
export interface AuthConfig {
  local_enabled: boolean;
  sso_enabled: boolean;
  sso_label: string;
}

export interface LoginRequest {
  username: string;
  password: string;
}

export interface UserCreate {
  username: string;
  display_name: string;
  role: UserRole;
  password: string;
  email?: string | null;
}

export interface UserUpdate {
  display_name?: string | null;
  role?: UserRole | null;
  password?: string | null;
  email?: string | null;
  disabled?: boolean | null;
}

export interface PasswordChange {
  current: string;
  new: string;
}

export interface WsTicket {
  ticket: string;
  expires_at: string;
}


// ------------------------------------------------------------------ the paired phone's events (temporary widget)
/** A CloudEvents 1.0 envelope from the phone edge (miva_contracts.events.CloudEvent). `data` may carry phone
 * numbers: personal data, masked when shown. */
export interface CloudEvent {
  specversion: "1.0";
  id: string;
  source: string;
  type: string; // com.miva.<name>, e.g. com.miva.call.incoming.v1
  subject: string; // call/<call_id> | phone | contacts | history | command
  time: string;
  datacontenttype: "application/json";
  seq: number;
  data: Record<string, unknown>;
}

export type PhoneLane = "direct" | "kafka";
export type LaneStatus = "live" | "connecting" | "down" | "off";

/** One phone event as the listener heard it; `lanes`: every lane it arrived on, the first one first. */
export interface PhoneEventItem {
  event: CloudEvent;
  lanes: PhoneLane[];
  received_at: string;
  latency_ms: number | null;
}

/** The listener's view of both lanes, counted since it started. */
export interface PhoneListenerStats {
  started_at: string;
  updated_at: string;
  direct: LaneStatus;
  kafka: LaneStatus;
  direct_events: number;
  kafka_events: number;
  duplicates: number;
  gaps_open: number;
  gaps_lost: number;
  last_event_at: string | null;
}

/** WS /phone/events/stream: a new event, a late lane for one already shown, or the listener's status. */
export interface PhoneEventFrame {
  type: "event" | "lane" | "stats";
  item?: PhoneEventItem | null;
  event_id?: string | null;
  via?: PhoneLane | null;
  stats?: PhoneListenerStats | null;
}

// ------------------------------------------------------------------ phone calls (MIVA's caller agent)
/** libs/contracts console.PhoneCallStatus */
export type PhoneCallStatus = "connecting" | "talking" | "waiting_owner" | "owner_taking" | "ended";

export interface PhoneTakenMessage {
  text: string;
  caller_name: string | null;
  callback: string | null;
  at: string;
}

/** One phone call MIVA is on. `party`: the contact name or the number masked (never a full number). */
/** A form filled on a call (a call cue's voice, e.g. an issue report); its fields come from a local rule. */
export interface PhoneReportField {
  id: string;
  label: string;
  value: string | null;
  required: boolean;
  unclear: string | null;
}

export interface PhoneReport {
  form: string;
  title: string;
  fields: PhoneReportField[];
  submitted: boolean;
}

export interface PhoneCallView {
  session_id: string;
  subject: string;
  direction: "outgoing" | "incoming";
  party: string;
  status: PhoneCallStatus;
  started_at: string;
  ended_at: string | null;
  purpose: string | null;
  owner_request: string | null;
  owner_reply: "take" | "busy" | null;
  messages: PhoneTakenMessage[];
  summary: string | null;
  end_reason: string | null;
  report: PhoneReport | null;
}

/** One turn of a call's live transcript; sent again as it grows (same `turn`). */
export interface PhoneTranscriptLine {
  session_id: string;
  turn: number;
  speaker: "caller" | "miva";
  text: string;
  at: string;
  final: boolean;
}

/** WS /phone/calls/stream */
export interface PhoneCallFrame {
  type: "call" | "line";
  call: PhoneCallView | null;
  line: PhoneTranscriptLine | null;
}

/** miva-wss's answer to the owner's Take / Busy (POST /phone/calls/{id}/owner-reply). */
export interface CallDeskResult {
  ok: boolean;
  detail: string;
}

/** libs/contracts console.PhoneBluetooth: the paired phone's link as the phone edge reports it. */
export interface PhoneBluetooth {
  paired: boolean;
  connected: boolean;
  /** UNTRUSTED: the phone's own Bluetooth name. */
  phone_name: string | null;
  /** The phone's hands-free gateway is up: calls can be placed and answered. */
  telephony: boolean;
}

/** libs/contracts console.PhoneAutoAnswer: whether MIVA answers incoming calls. */
export interface PhoneAutoAnswer {
  enabled: boolean;
  /** Who last changed it; null = the configured default. */
  by: string | null;
  at: string | null;
}

/** GET /phone/controls (and each control's answer). A part the backend could not reach is null, with its error. */
export interface PhoneControls {
  bluetooth: PhoneBluetooth | null;
  bluetooth_error: string | null;
  auto_answer: PhoneAutoAnswer | null;
  auto_answer_error: string | null;
  detail: string | null;
}

/** POST /phone/controls/bluetooth (who pressed it comes from the session). */
export interface PhoneBluetoothAction {
  action: "connect" | "disconnect";
}

/** POST /phone/controls/auto-answer (who switched it comes from the session). */
export interface PhoneAutoAnswerChange {
  enabled: boolean;
}
