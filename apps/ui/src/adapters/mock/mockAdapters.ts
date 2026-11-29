/** In-browser stand-ins for the backend and voice agent. Same ports as the live adapters; no network. */
import type {
  AlertEvent,
  ChatContext,
  ChatEvent,
  ChatTurn,
  ConsoleEvent,
  ConsoleFrame,
  IncidentSummary,
  Severity,
  TimeRange,
  WidgetSpec,
} from "../../contracts";
import type { LinkStatus, MivaChat, SreDataSource, Unsubscribe, VoiceLink, VoiceState } from "../ports";
import { buildSnapshot, seedState, type MockState } from "./sampleData";

const sleep = (ms: number, signal?: AbortSignal) =>
  new Promise<void>((resolve, reject) => {
    const t = setTimeout(resolve, ms);
    signal?.addEventListener("abort", () => {
      clearTimeout(t);
      reject(new DOMException("aborted", "AbortError"));
    });
  });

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

export class MockVoice implements VoiceLink {
  private stateCbs = new Set<(s: VoiceState, d?: string) => void>();
  private transcriptCbs = new Set<(t: ChatTurn, final: boolean) => void>();

  async start() {
    this.emit("connecting");
    await sleep(250);
    this.emit("listening");
  }

  async stop() {
    this.emit("idle");
  }

  context: ChatContext | null = null;
  setContext(context: ChatContext) {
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

  private emit(s: VoiceState) {
    this.stateCbs.forEach((cb) => cb(s));
  }
}
