/** In-browser stand-ins for the backend and voice agent. Same ports as the live adapters; no network. */
import type {
  AlertEvent,
  ChatEvent,
  ChatTurn,
  CloseAction,
  CloseOutcome,
  ConsoleEvent,
  ConsoleFrame,
  FormField,
  IncidentSummary,
  DismissAllResult,
  TriageAction,
  TriageNotice,
  UserActivity,
  PendingAction,
  ReportOutcome,
  Severity,
  TicketFormView,
  TimeRange,
  VoiceApprovalResult,
  WidgetSpec,
} from "../../contracts";
import type { LinkStatus, MivaChat, SreDataSource, Unsubscribe, VoiceContext, VoiceLink, VoiceState } from "../ports";
import { buildSnapshot, seedState, type MockState } from "./sampleData";

const sleep = (ms: number, signal?: AbortSignal) =>
  new Promise<void>((resolve, reject) => {
    const t = setTimeout(resolve, ms);
    signal?.addEventListener("abort", () => {
      clearTimeout(t);
      reject(new DOMException("aborted", "AbortError"));
    });
  });

/** Same rule as the backend's triage desk `revertible()`. */
export function mockRevertible(n: TriageNotice): boolean {
  if (n.status !== "resolved" || n.reverted_by) return false;
  if (n.decision === "dismiss") return true;
  if (n.kind === "ambiguous" && n.match) return n.decision === "same" || (n.decision === "new" && !!n.incident_id);
  return false;
}

export class MockSreData implements SreDataSource {
  private state: MockState;
  private listeners = new Set<(e: ConsoleFrame) => void>();
  private tick: ReturnType<typeof setInterval> | null = null;
  private seq = 100;
  private demoQueued = false;

  constructor(
    private readonly clock: () => number = Date.now,
    private readonly latencyMs = 150,
    private readonly liveEveryMs = 25_000,
    /** Sample-data demo: raise a critical alert this long after the first subscriber (0 = never). */
    private readonly demoAlertAfterMs = 0,
  ) {
    this.state = seedState(clock());
  }

  /** What the backend sends when a SEV1 opens (sample data: the CH-04 incident). */
  raiseAlert(level: AlertEvent["level"] = "critical") {
    const inc = this.state.incidents.find((i) => i.severity === (level === "critical" ? "SEV1" : "SEV2")) ?? this.state.incidents[0];
    const frame: AlertEvent = {
      type: "alert",
      incident_id: inc.id,
      level,
      severity: inc.severity,
      channel: inc.channel,
      summary: inc.summary,
      sound: level === "critical",
      ts: new Date(this.clock()).toISOString(),
    };
    this.listeners.forEach((l) => l(frame));
  }

  acknowledged: string[] = [];

  async acknowledgeAlert(incidentId: string) {
    if (this.latencyMs) await sleep(this.latencyMs);
    this.acknowledged.push(incidentId);
  }

  async snapshot(range: TimeRange, signal?: AbortSignal) {
    if (this.latencyMs) await sleep(this.latencyMs, signal);
    return structuredClone(buildSnapshot(this.state, range, this.clock()));
  }

  async summaries(signal?: AbortSignal) {
    if (this.latencyMs) await sleep(this.latencyMs, signal);
    return structuredClone(this.state.summaries);
  }

  async closeReviews(signal?: AbortSignal) {
    if (this.latencyMs) await sleep(this.latencyMs, signal);
    return structuredClone(this.state.closeReviews);
  }

  /** Sample data: Close removes it (and closes the incident row); Monitor keeps it, as monitoring, with the edits. */
  async decideClose(incidentId: string, action: CloseAction, details: IncidentSummary): Promise<CloseOutcome> {
    if (this.latencyMs) await sleep(this.latencyMs);
    const item = this.state.closeReviews.find((c) => c.incident_id === incidentId);
    if (!item) throw new Error("MIVA has not asked to close that incident.");
    if (action === "close" && item.on_bridge) throw new Error("MIVA is still on the bridge: end the call first.");
    const by = "console:sample";
    if (action === "monitor") {
      Object.assign(item, { status: "monitoring", details: structuredClone(details), decided_by: by });
    } else {
      this.state.closeReviews = this.state.closeReviews.filter((c) => c.incident_id !== incidentId);
      const row = this.state.incidents.find((i) => i.id === incidentId);
      if (row) row.status = "closed";
    }
    this.push("MIVA", action === "close" ? `incident closed by ${by}` : `kept under monitoring by ${by}`, null,
      action === "close" ? "ok" : "info", action === "close" ? "ticket closed" : null, incidentId);
    const event: ConsoleEvent = { type: "incident", incident_id: incidentId, ts: new Date(this.clock()).toISOString() };
    this.listeners.forEach((l) => l(event));
    return {
      incident_id: incidentId, action, status: action === "close" ? "closed" : "mitigated", ticket_id: item.ticket_id,
      ticket_closed: action === "close", learned: action === "close",
      detail: action === "close" ? "closed, ticket closed, learned" : "kept open and watched",
    };
  }

  async triage(signal?: AbortSignal) {
    if (this.latencyMs) await sleep(this.latencyMs, signal);
    return structuredClone(this.state.triage);
  }

  /** Sample data: the decision resolves the notice; raising a ticket / a new issue says what it opened. */
  async decideTriage(noticeId: string, action: TriageAction) {
    if (this.latencyMs) await sleep(this.latencyMs);
    return this.decideNow(noticeId, action, "button");
  }

  private decideNow(noticeId: string, action: TriageAction, via: UserActivity["via"]): TriageNotice {
    const n = this.state.triage.find((x) => x.id === noticeId);
    if (!n) throw new Error("no such notice");
    if (n.status !== "open") throw new Error("this notice is already resolved");
    if (!n.actions.includes(action)) throw new Error(`'${action}' is not an option on this notice`);
    const outcome =
      action === "raise_ticket" || action === "new"
        ? `opened INC-${this.seq++}; ticket T-${this.seq++}`
        : action === "same"
          ? `attached to ${n.match?.incident_id ?? "the open incident"}`
          : "dismissed";
    const now = new Date(this.clock()).toISOString();
    Object.assign(n, { status: "resolved", decision: action, decided_by: "console:sample", outcome, decided_at: now, updated_at: now });
    if (n.kind === "ambiguous" && action === "new") n.incident_id = outcome.split(";")[0].split(" ")[1];
    this.remember(n, via);
    this.changed(n);
    return structuredClone(n);
  }

  private changed(n: TriageNotice) {
    const event: ConsoleEvent = { type: "triage", incident_id: n.incident_id, ts: new Date(this.clock()).toISOString() };
    this.listeners.forEach((l) => l(event));
  }

  /** The person's history (sample data: one signed-in person). */
  history: UserActivity[] = [];

  private remember(n: TriageNotice, via: UserActivity["via"]) {
    const revert = via === "revert";
    this.history.unshift({
      id: `ACT-${this.seq++}`, ts: new Date(this.clock()).toISOString(),
      kind: revert ? "triage_revert" : "triage_decision", action: n.decision, via, notice_id: n.id,
      incident_id: n.incident_id ?? n.match?.incident_id ?? null, tool: null,
      summary: `${revert ? "Reverted" : n.decision} · ${n.kind} notice ${n.id}${n.channel ? ` on ${n.channel}` : ""}: ${n.outcome ?? ""} · ${n.summary}`,
      revertible: !revert && mockRevertible(n), reverted_at: null,
    });
  }

  async dismissAllTriage(): Promise<DismissAllResult> {
    if (this.latencyMs) await sleep(this.latencyMs);
    const decided: TriageNotice[] = [];
    const skipped: string[] = [];
    for (const n of this.state.triage.filter((x) => x.status === "open")) {
      const action = n.kind === "ambiguous" ? n.default_action : n.actions.includes("dismiss") ? "dismiss" : null;
      if (!action || !n.actions.includes(action)) skipped.push(n.id);
      else decided.push(this.decideNow(n.id, action, "dismiss_all"));
    }
    return { decided, skipped };
  }

  async revertTriage(noticeId: string): Promise<TriageNotice> {
    if (this.latencyMs) await sleep(this.latencyMs);
    const n = this.state.triage.find((x) => x.id === noticeId);
    if (!n) throw new Error("no such notice");
    if (!mockRevertible(n)) throw new Error("this decision can't be undone here; ask MIVA to look at it");
    const now = new Date(this.clock()).toISOString();
    if (n.decision === "dismiss") Object.assign(n, { status: "open", decision: null, decided_by: null, decided_at: null, outcome: null, default_at: null });
    else if (n.decision === "same") Object.assign(n, { decision: "new", outcome: `reverted to a new issue: opened INC-${this.seq++}` });
    else Object.assign(n, { decision: "same", outcome: `reverted to the same issue: merged ${n.incident_id} into ${n.match?.incident_id}` });
    Object.assign(n, { reverted_by: "console:sample", updated_at: now });
    const mine = this.history.find((a) => a.notice_id === noticeId && a.kind === "triage_decision" && !a.reverted_at);
    if (mine) Object.assign(mine, { reverted_at: now, revertible: false });
    this.remember(n, "revert");
    this.changed(n);
    return structuredClone(n);
  }

  async myHistory(signal?: AbortSignal): Promise<UserActivity[]> {
    if (this.latencyMs) await sleep(this.latencyMs, signal);
    return structuredClone(this.history);
  }

  /** What the backend keeps: the approved text (sample data: it just leaves the review queue). */
  approved: { incident_id: string; summary: IncidentSummary }[] = [];

  async approveSummary(incidentId: string, summary: IncidentSummary) {
    if (this.latencyMs) await sleep(this.latencyMs);
    if (!this.state.summaries.some((s) => s.incident_id === incidentId)) throw new Error("No summary is waiting for review on that incident.");
    this.state.summaries = this.state.summaries.filter((s) => s.incident_id !== incidentId);
    this.approved.push({ incident_id: incidentId, summary: structuredClone(summary) });
    this.push("Summarizer", `summary approved for ${incidentId}`, null, "ok", "stored on the incident", incidentId);
    const event: ConsoleEvent = { type: "summary", incident_id: incidentId, ts: new Date(this.clock()).toISOString() };
    this.listeners.forEach((l) => l(event));
  }

  subscribe(onEvent: (e: ConsoleFrame) => void, onStatus?: (s: LinkStatus) => void): Unsubscribe {
    this.listeners.add(onEvent);
    onStatus?.("live");
    if (!this.tick && this.liveEveryMs > 0) this.tick = setInterval(() => this.heartbeat(), this.liveEveryMs);
    if (this.demoAlertAfterMs > 0 && !this.demoQueued) {
      this.demoQueued = true;
      setTimeout(() => this.raiseAlert("critical"), this.demoAlertAfterMs);
    }
    return () => {
      this.listeners.delete(onEvent);
      if (!this.listeners.size && this.tick) {
        clearInterval(this.tick);
        this.tick = null;
      }
    };
  }

  async decide(token: string, approved: boolean) {
    const pending = this.state.approvals.find((a) => a.token === token);
    if (!pending) throw new Error("That approval has expired or was already decided.");
    this.state.approvals = this.state.approvals.filter((a) => a.token !== token);
    this.push("Executor", `${approved ? "ran" : "dropped"}: ${pending.readback.toLowerCase()}`, pending.request.tool,
      approved ? "ok" : "denied", approved ? "approved from the console" : "rejected from the console",
      pending.request.incident_id);
  }

  /** Simulated live feed: MIVA keeps working on the SEV1. */
  private heartbeat() {
    const lines: [string, string, string | null][] = [
      ["Voice", "answered a question on the INC-2041 bridge", null],
      ["Research", "re-checked encoder B logs", "get_logs"],
      ["Executor", "polled lip-sync probe on CH-04", "get_asset_status"],
    ];
    const [agent, summary, tool] = lines[this.seq % lines.length];
    this.push(agent, summary, tool, "ok", null, "INC-2041");
  }

  private push(agent: string, summary: string, tool: string | null, outcome: "ok" | "denied" | "info",
    detail: string | null, incident: string) {
    const ts = new Date(this.clock()).toISOString();
    this.state.activity = [
      { id: `ACT-${++this.seq}`, ts, incident_id: incident, agent, summary, tool, outcome, detail },
      ...this.state.activity,
    ].slice(0, 50);
    const event: ConsoleEvent = { type: "activity", incident_id: incident, ts };
    this.listeners.forEach((l) => l(event));
  }
}

// ------------------------------------------------------------------ widget drafting (mock of MIVA)
const SEVERITIES: Severity[] = ["SEV1", "SEV2", "SEV3", "SEV4"];

/** Very small keyword reading of a widget request. The real MIVA drafts the same WidgetSpec with Gemini. */
export function draftSpec(prompt: string, id = `w-${Date.now().toString(36)}`): WidgetSpec | null {
  const p = prompt.toLowerCase();
  if (!/(widget|chart|graph|show|table|count|how many)/.test(p)) return null;
  const severity = SEVERITIES.filter((s) => p.includes(s.toLowerCase()));
  const group_by: WidgetSpec["group_by"] = p.includes("owner")
    ? "owner"
    : p.includes("status")
      ? "status"
      : p.includes("severity")
        ? "severity"
        : "channel";
  const window: TimeRange = /week|7 ?d/.test(p) ? "7d" : /hour|1 ?h/.test(p) ? "1h" : "24h";
  const viz: WidgetSpec["viz"] = p.includes("table") ? "table" : /count|how many|number/.test(p) ? "stat" : "bars";
  const sevLabel = severity.length ? severity.join(" + ") : "All";
  const windowLabel = { "1h": "last hour", "24h": "last 24 h", "7d": "this week" }[window];
  return {
    id,
    title: `${sevLabel} incidents by ${group_by}, ${windowLabel}`,
    source: "incidents",
    filter: { ...(severity.length ? { severity } : {}), window },
    group_by,
    viz,
  };
}

export class MockChat implements MivaChat {
  constructor(private readonly wordDelayMs = 35) {}

  async *send(_history: ChatTurn[], text: string, signal?: AbortSignal): AsyncIterable<ChatEvent> {
    const spec = draftSpec(text);
    const reply = spec
      ? `Here is a draft widget: ${spec.title}. Add it to the dashboard if it looks right, or tell me what to change.`
      : "I'm running on sample data right now, so I can't look that up yet. Once the backend is connected I'll answer here.";
    for (const word of reply.split(/(?<= )/)) {
      await sleep(this.wordDelayMs, signal);
      yield { type: "text", delta: word };
    }
    if (spec) yield { type: "widget", spec };
    yield { type: "done" };
  }
}

/**
 * Sample-mode voice. On the operator console, pressing talk plays a scripted ticket intake: MIVA asks one question
 * at a time and the form card fills in, then waits for Send (or Cancel) like the real voice agent does.
 */
export class MockVoice implements VoiceLink {
  private stateCbs = new Set<(s: VoiceState, d?: string) => void>();
  private transcriptCbs = new Set<(t: ChatTurn, final: boolean) => void>();
  private formCbs = new Set<(f: TicketFormView) => void>();
  private ticketCbs = new Set<(o: ReportOutcome) => void>();
  private form: TicketFormView | null = null;
  private run = 0;
  context: VoiceContext | null = null;

  constructor(private readonly stepMs = 900) {}

  async start() {
    this.emit("connecting");
    await sleep(Math.min(250, this.stepMs));
    this.emit("listening");
    if (this.context?.console === "operator") void this.intake(++this.run);
  }

  async stop() {
    this.run++;
    this.emit("idle");
  }

  setContext(context: VoiceContext) {
    this.context = context;
  }

  onState(cb: (s: VoiceState, d?: string) => void): Unsubscribe {
    this.stateCbs.add(cb);
    return () => this.stateCbs.delete(cb);
  }

  onTranscript(cb: (t: ChatTurn, final: boolean) => void): Unsubscribe {
    this.transcriptCbs.add(cb);
    return () => this.transcriptCbs.delete(cb);
  }

  onForm(cb: (f: TicketFormView) => void): Unsubscribe {
    this.formCbs.add(cb);
    return () => this.formCbs.delete(cb);
  }

  onTicket(cb: (o: ReportOutcome) => void): Unsubscribe {
    this.ticketCbs.add(cb);
    return () => this.ticketCbs.delete(cb);
  }

  async confirmTicket(accept: boolean) {
    if (!this.form || this.form.status !== "confirming") return;
    if (!accept) return this.setForm({ ...this.form, status: "cancelled", readback: null });
    this.setForm({ ...this.form, status: "sending" });
    await sleep(this.stepMs);
    this.setForm({ ...this.form, status: "sent", readback: null });
    const outcome: ReportOutcome = {
      incident_id: "INC-2051",
      merged: false,
      severity: "SEV2",
      ticket_id: "T-1042",
      ticket_url: null,
      ticket_reused: false,
      related_tickets: ["T-1037"],
      match_score: 0.21,
    };
    this.ticketCbs.forEach((cb) => cb(outcome));
    this.say("miva", "Ticket T-1042 raised as SEV2 on INC-2051, linked to T-1037. Playout SRE is on it.");
  }

  // The scripted voice asks for no approvals.
  onApproval(_cb: (p: PendingAction) => void): Unsubscribe {
    return () => undefined;
  }

  onApprovalResult(_cb: (r: VoiceApprovalResult) => void): Unsubscribe {
    return () => undefined;
  }

  async decideApproval(_token: string, _approved: boolean): Promise<void> {}

  async editForm(field: FormField, value: string) {
    const f = this.form ?? emptyForm();
    const values = { ...f.values, [field]: value };
    const missing = INTAKE_FIELDS.filter((k) => !values[k]);
    this.setForm({ ...f, values, missing, status: missing.length ? "filling" : "confirming", readback: missing.length ? null : readback(values) });
  }

  /** The scripted conversation (sample data only). */
  private async intake(run: number) {
    const source = this.context?.source_id ?? "CH-04-A";
    const [, num, side] = /^CH-(\d+)-?([AB])?$/.exec(source) ?? [];
    const channel = num ? `CH-${num}` : "CH-04";
    const steps: [ChatTurn["role"], string, Partial<Record<FormField, string>>][] = [
      ["user", `${channel} looks wrong, raise a ticket.`, { channel, ...(side ? { side } : {}) }],
      ["miva", `On it. What exactly are you seeing on ${channel}?`, {}],
      ["user", "The picture froze about two minutes ago.", { symptom: "picture frozen", started: "about two minutes ago" }],
      ["miva", "Is that output on air right now?", {}],
      ["user", "Yes, viewers have a frozen frame.", { on_air: "yes", viewer_impact: "frozen frame" }],
      ["miva", "Have you tried anything yet?", {}],
      ["user", "Nothing yet.", { tried: "nothing yet" }],
    ];
    this.setForm(emptyForm());
    for (const [role, text, values] of steps) {
      await sleep(this.stepMs);
      if (run !== this.run) return;
      this.say(role, text);
      for (const [k, v] of Object.entries(values)) await this.editForm(k as FormField, v);
    }
    if (run === this.run && this.form?.readback) this.say("miva", `${this.form.readback} Shall I send it?`);
  }

  private say(role: ChatTurn["role"], text: string) {
    this.emit(role === "miva" ? "speaking" : "listening");
    this.transcriptCbs.forEach((cb) => cb({ role, text }, true));
  }

  private setForm(f: TicketFormView) {
    this.form = f;
    this.formCbs.forEach((cb) => cb(f));
  }

  private emit(s: VoiceState) {
    this.stateCbs.forEach((cb) => cb(s));
  }
}

const INTAKE_FIELDS: FormField[] = ["channel", "symptom", "started", "on_air", "viewer_impact", "tried"];
const emptyForm = (): TicketFormView => ({ status: "filling", values: {}, missing: [...INTAKE_FIELDS], readback: null, error: null });
const readback = (v: Partial<Record<FormField, string>>) =>
  `${v.channel}${v.side ? ` side ${v.side}` : ""}: ${v.symptom}, since ${v.started}, ${v.on_air === "yes" ? "on air" : "not on air"}. Viewers: ${v.viewer_impact}. Tried: ${v.tried}.`;
