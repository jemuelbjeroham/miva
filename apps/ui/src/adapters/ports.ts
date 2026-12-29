/**
 * Ports: everything the UI needs from the outside world. Components only ever see these interfaces; the concrete
 * adapters (mock or live HTTP/WS) are chosen once, in the composition root `adapters/index.ts`.
 */
import type {
  ActivityItem,
  CallDeskResult,
  PhoneCallFrame,
  PhoneControls,
  PhoneEventFrame,
  ChatContext,
  ChatEvent,
  ChatTurn,
  ConsoleFrame,
  ConsoleKind,
  ConversationInfo,
  ConversationTurn,
  FormField,
  OperatorSnapshot,
  PendingAction,
  ReportOutcome,
  SourceDetail,
  SourceState,
  SreSnapshot,
  SummaryForReview,
  IncidentSummary,
  CloseAction,
  CloseOutcome,
  CloseReviewItem,
  DismissAllResult,
  TriageAction,
  TriageNotice,
  UserActivity,
  AuthConfig,
  SessionInfo,
  UserCreate,
  UserProfile,
  UserUpdate,
  TicketFormView,
  TimeRange,
  VoiceApprovalResult,
  VoiceContextFrame,
  WidgetSpec,
} from "../contracts";
import type { Logger } from "../lib/log";

export type Unsubscribe = () => void;
export type LinkStatus = "connecting" | "live" | "offline";

// ------------------------------------------------------------------ shared
/** Backend push channel (WS /events). Both consoles refetch their snapshot when something changes. */
export interface ConsoleEvents {
  subscribe(onEvent: (event: ConsoleFrame) => void, onStatus?: (status: LinkStatus) => void): Unsubscribe;
}

/**
 * Approve or reject a pending action. The approver's identity and role come from the signed-in seat on the
 * transport (session cookie), never from this payload.
 */
export interface ApprovalDecider {
  decide(token: string, approved: boolean): Promise<void>;
}

/** Sample-mode text replies (mock adapters only). Streams the reply; a reply may carry a drafted widget. */
export interface MivaChat {
  send(history: ChatTurn[], text: string, signal?: AbortSignal, context?: ChatContext): AsyncIterable<ChatEvent>;
}

export type VoiceState = "idle" | "connecting" | "listening" | "thinking" | "speaking" | "error";

/** What the speaker is looking at: the console, the selected source / incident, and the alarms on screen. */
export type VoiceContext = Omit<VoiceContextFrame, "type">;

/**
 * The cards MIVA's console agent drives, by voice or by chat alike: the ticket form it fills in by asking, and the
 * approval cards for actions waiting for a person (human in the loop).
 */
export interface ConsoleCards {
  /** The ticket form as MIVA fills it in (checked by the voice agent's code). */
  onForm(cb: (form: TicketFormView) => void): Unsubscribe;
  /** The ticket was sent: what the backend did with it. */
  onTicket(cb: (outcome: ReportOutcome) => void): Unsubscribe;
  /** Send (true) or Cancel (false) on the form card. Counts as the operator's own confirmation. */
  confirmTicket(accept: boolean): Promise<void>;
  /** The operator corrects a field by typing. */
  editForm(field: FormField, value: string): Promise<void>;
  /** An action MIVA asked for waits for a person's approval (human in the loop): show the approval card. */
  onApproval(cb: (pending: PendingAction) => void): Unsubscribe;
  /** What happened after Approve / Reject (or expiry). */
  onApprovalResult(cb: (result: VoiceApprovalResult) => void): Unsubscribe;
  /** Approve / Reject clicked on the card. The only way to approve: speech or chat text never does. */
  decideApproval(token: string, approved: boolean): Promise<void>;
}

/** Push-to-talk voice session with MIVA (console seat), plus the ticket form and approval cards. */
export interface VoiceLink extends ConsoleCards {
  start(): Promise<void>;
  stop(): Promise<void>;
  /** Sent when the session opens and whenever it changes (MIVA refreshes its context). */
  setContext(context: VoiceContext): void;
  onState(cb: (state: VoiceState, detail?: string) => void): Unsubscribe;
  onTranscript(cb: (turn: ChatTurn, final: boolean) => void): Unsubscribe;
}

export type ChatState = "idle" | "connecting" | "ready" | "thinking" | "closing" | "offline";

/** A reply from MIVA in the chat. Sample mode may attach a drafted widget. */
export interface ChatReply extends ChatTurn {
  widget?: WidgetSpec;
}

/**
 * Text chat with the console's MIVA agent (WS /chat on the voice agent): the same tools, ticket form and approval
 * cards as voice. The conversation is stored on the backend under its id and compacted there.
 */
export interface ChatLink extends ConsoleCards {
  /** Connect to a stored conversation (its turns arrive in `onConversation`), or `null`: a new one starts with
   * the first message. */
  open(console: ConsoleKind, conversationId: string | null): Promise<void>;
  /** Send what the person typed (connects first if needed). */
  send(text: string): Promise<void>;
  setContext(context: VoiceContext): void;
  /** Close the conversation: MIVA finishes, the compaction agent writes its description. Resolves with it. */
  close(): Promise<ConversationInfo | null>;
  /** Leave without closing (page change): the conversation stays open on the backend. */
  disconnect(): void;
  /** The conversation's header; `turns` is set when it was (re)opened, null on later header changes. */
  onConversation(cb: (info: ConversationInfo, turns: ConversationTurn[] | null) => void): Unsubscribe;
  onReply(cb: (reply: ChatReply) => void): Unsubscribe;
  /** MIVA's reply while it is being written: the whole reply so far, each time it grows ("" = withdrawn, MIVA
   * starts over). The final reply arrives in `onReply` and replaces it. */
  onPartial(cb: (textSoFar: string) => void): Unsubscribe;
  onState(cb: (state: ChatState, detail?: string) => void): Unsubscribe;
}

/** The console's conversations (backend /conversations): the conversations widget. */
export interface ConversationStore {
  list(console: ConsoleKind, signal?: AbortSignal): Promise<ConversationInfo[]>;
  rename(conversationId: string, title: string): Promise<ConversationInfo>;
  remove(conversationId: string): Promise<void>;
}

/**
 * MIVA's live activity (backend WS /activity/stream): what each agent does, per incident, as it happens. The
 * executor's actions wait for a person here: Approve / Reject goes to POST /sre/executor/approvals/{token} (only
 * tokens the executor is waiting on; the approver comes from the console seat, never from this payload).
 */
export interface ActivityStream {
  /** The backlog first (oldest first), then each new item. */
  subscribe(onItem: (item: ActivityItem) => void, onStatus?: (status: LinkStatus) => void): Unsubscribe;
  /** Every step kept for one incident (GET /activity?incident_id=), oldest first: its "earlier steps". */
  history(incidentId: string): Promise<ActivityItem[]>;
  decide(token: string, approved: boolean): Promise<void>;
}

/**
 * The paired phone's events (backend WS /phone/events/stream): what the phone events listener heard on the edge's
 * live stream and on Kafka, each event once. Temporary: the SRE console's phone events widget.
 */
export interface PhoneEventsStream {
  /** The backlog first (oldest first, as `event` frames), then each new frame. */
  subscribe(onFrame: (frame: PhoneEventFrame) => void, onStatus?: (status: LinkStatus) => void): Unsubscribe;
}

/**
 * The phone calls MIVA's caller agent is on (backend WS /phone/calls/stream): each call's state and live transcript.
 * `reply`: the owner's answer when a caller asks for them (Take: they pick up the phone; Busy: MIVA takes a message).
 */
export interface PhoneCallsPort {
  /** The latest calls and their transcripts first, then each change. */
  subscribe(onFrame: (frame: PhoneCallFrame) => void, onStatus?: (status: LinkStatus) => void): Unsubscribe;
  reply(sessionId: string, decision: "take" | "busy"): Promise<CallDeskResult>;
}

/**
 * The SRE console's phone controls (backend /phone/controls): the paired phone's Bluetooth link (connect /
 * disconnect, as the signed-in user) and MIVA's auto-answer switch. Each control answers with the fresh state.
 */
export interface PhoneControlsPort {
  state(signal?: AbortSignal): Promise<PhoneControls>;
  bluetooth(action: "connect" | "disconnect"): Promise<PhoneControls>;
  autoAnswer(enabled: boolean): Promise<PhoneControls>;
}

// ------------------------------------------------------------------ sign-in and user management
export interface AuthPort {
  config(signal?: AbortSignal): Promise<AuthConfig>;
  /** The current session, or null when nobody is signed in. */
  me(signal?: AbortSignal): Promise<SessionInfo | null>;
  login(username: string, password: string): Promise<SessionInfo>;
  logout(): Promise<void>;
  changePassword(current: string, next: string): Promise<void>;
  /** A one-minute ticket for the voice agent's socket on this console (null: not needed). */
  wsTicket(console: "operator" | "sre"): Promise<string | null>;
  /** Where the SSO button sends the browser (the backend redirects to the organisation's sign-in). */
  ssoUrl(): string;
  users(signal?: AbortSignal): Promise<UserProfile[]>;
  createUser(body: UserCreate): Promise<UserProfile>;
  updateUser(id: string, body: UserUpdate): Promise<UserProfile>;
  deleteUser(id: string): Promise<void>;
}

// ------------------------------------------------------------------ SRE console
/** Read model for the SRE overview, plus approval decisions. */
export interface SreDataSource extends ConsoleEvents, ApprovalDecider {
  snapshot(range: TimeRange, signal?: AbortSignal): Promise<SreSnapshot>;
  /** Stop a critical alert's sound and glow for everyone. Who acknowledged comes from the session. */
  acknowledgeAlert(incidentId: string): Promise<void>;
  /** Meeting summaries the summarizer drafted after a bridge call, waiting for an SRE's review. */
  summaries(signal?: AbortSignal): Promise<SummaryForReview[]>;
  /** Approve a summary (as drafted or edited). It is then stored on the incident and learned when it closes. */
  approveSummary(incidentId: string, summary: IncidentSummary): Promise<void>;
  /** Incidents MIVA asks to close after a fix held, and those kept under monitoring. */
  closeReviews(signal?: AbortSignal): Promise<CloseReviewItem[]>;
  /** Close (incident + ticket, learned) or Monitor (kept open and watched), with the details as edited. */
  decideClose(incidentId: string, action: CloseAction, details: IncidentSummary): Promise<CloseOutcome>;
  /** What MIVA decided about the alarms it detected and the incidents it watches, newest first. */
  triage(signal?: AbortSignal): Promise<TriageNotice[]>;
  /** The SRE's answer to a notice (raise a ticket, same / new issue, dismiss). Who decided: the session. */
  decideTriage(noticeId: string, action: TriageAction): Promise<TriageNotice>;
  /** Settle every open notice the way MIVA decided it. Each one lands in the person's history. */
  dismissAllTriage(): Promise<DismissAllResult>;
  /** Undo the person's decision on a notice (once): a dismissed one opens again; same / new issue swap. */
  revertTriage(noticeId: string): Promise<TriageNotice>;
  /** What the signed-in person did on the console, newest first. */
  myHistory(signal?: AbortSignal): Promise<UserActivity[]>;
}

/** Where the SRE dashboard layout is kept (this browser now; the user's profile on the backend later). */
export interface LayoutStore {
  load(): Promise<StoredLayout | null>;
  save(layout: StoredLayout): Promise<void>;
}

export interface StoredLayout {
  version: 1;
  widgets: WidgetPlacement[];
  custom: WidgetSpec[];
}

export interface WidgetPlacement {
  id: string; // unique per placement
  type: string; // registry key, or "custom:<spec id>"
  span: number; // columns of 12
}

// ------------------------------------------------------------------ operator console
/**
 * Every source on the multiviewer wall, with live alarms and meters. In production the backend aggregates the
 * multiviewer + probe adapters and streams changes; the UI never talks to a multiviewer directly.
 */
export interface SourceFeed {
  list(signal?: AbortSignal): Promise<SourceState[]>;
  /** Changed sources only (a few times per second at most). */
  subscribe(onChange: (changed: SourceState[]) => void, onStatus?: (status: LinkStatus) => void): Unsubscribe;
}

/** Console state around the wall: seat, layout, approvals, bridges; and per-source detail. */
export interface OperatorDataSource extends ConsoleEvents, ApprovalDecider {
  snapshot(layoutId: string | null, signal?: AbortSignal): Promise<OperatorSnapshot>;
  sourceDetail(sourceId: string, signal?: AbortSignal): Promise<SourceDetail>;
}

// ------------------------------------------------------------------ composition
export interface Adapters {
  mode: "mock" | "live";
  sre: SreDataSource;
  layout: LayoutStore;
  operator: OperatorDataSource;
  sources: SourceFeed;
  voice: VoiceLink;
  /** Text chat with the console's MIVA (operator or SRE, chosen when a conversation opens). */
  chat: ChatLink;
  conversations: ConversationStore;
  /** MIVA's live activity per incident (follows the voice source in sample mode, like chat). */
  activity: ActivityStream;
  /** The paired phone's events (follows the voice source in sample mode, like activity). */
  phoneEvents: PhoneEventsStream;
  phoneCalls: PhoneCallsPort;
  phoneControls: PhoneControlsPort;
  /** Structured logs (UiLogRecord). Pages and hooks log through it; the live adapters log HTTP/WS. */
  log: Logger;
  /** Sign-in, the session, and the admin's user management. */
  auth: AuthPort;
}
