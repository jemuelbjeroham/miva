/** In-browser stand-ins for the operator console's backend: the multiviewer source feed, console state and chat. */
import type {
  ChatContext,
  ChatEvent,
  ChatTurn,
  ConsoleEvent,
  OperatorSnapshot,
  PendingApproval,
  SourceDetail,
  SourceState,
} from "../../contracts";
import type { LinkStatus, MivaChat, OperatorDataSource, SourceFeed, Unsubscribe } from "../ports";
import { seedState } from "./sampleData";
import { LAYOUTS, buildDetail, buildSources, sourceTimeline, timecode } from "./sampleOperator";

const sleep = (ms: number, signal?: AbortSignal) =>
  new Promise<void>((resolve, reject) => {
    const t = setTimeout(resolve, ms);
    signal?.addEventListener("abort", () => {
      clearTimeout(t);
      reject(new DOMException("aborted", "AbortError"));
    });
  });

/** Simulated multiviewer + probes: meters and timecode move; alarms change when MIVA acts. */
export class MockSourceFeed implements SourceFeed {
  private sources: SourceState[];
  private listeners = new Set<(c: SourceState[]) => void>();
  private timer: ReturnType<typeof setInterval> | null = null;
  private tick = 0;

  constructor(
    private readonly clock: () => number = Date.now,
    private readonly everyMs = 400,
  ) {
    this.sources = buildSources(clock());
  }

  current(): SourceState[] {
    return this.sources;
  }

  async list(): Promise<SourceState[]> {
    return structuredClone(this.sources);
  }

  subscribe(onChange: (c: SourceState[]) => void, onStatus?: (s: LinkStatus) => void): Unsubscribe {
    this.listeners.add(onChange);
    onStatus?.("live");
    if (!this.timer && this.everyMs > 0) this.timer = setInterval(() => this.step(), this.everyMs);
    return () => {
      this.listeners.delete(onChange);
      if (!this.listeners.size && this.timer) {
        clearInterval(this.timer);
        this.timer = null;
      }
    };
  }

  /** Change sources and notify (used by the mock console when an approval runs). */
  update(id: string, fn: (s: SourceState) => SourceState) {
    this.sources = this.sources.map((s) => (s.id === id ? fn(s) : s));
    const changed = this.sources.find((s) => s.id === id);
    if (changed) this.emit([changed]);
  }

  /** One meter / timecode step for every source with audio. */
  step() {
    this.tick++;
    const now = this.clock();
    const changed: SourceState[] = [];
    this.sources = this.sources.map((s) => {
      const a = s.metrics.audio_dbfs;
      if (!a || a[0] <= -80) return s;
      const base = s.metrics.loudness_lufs !== null && s.metrics.loudness_lufs > -16 ? -4 : -13;
      const wob = (k: number) => Math.max(-60, Math.min(0, base + Math.sin(this.tick * 0.9 + s.id.length * k) * 5));
      const next = {
        ...s,
        metrics: { ...s.metrics, audio_dbfs: [wob(1), wob(1.7)] as [number, number], timecode: s.metrics.timecode ? timecode(now) : null },
        updated_at: new Date(now).toISOString(),
      };
      changed.push(next);
      return next;
    });
    this.emit(changed);
  }

  private emit(changed: SourceState[]) {
    if (!changed.length) return;
    const copy = structuredClone(changed);
    this.listeners.forEach((l) => l(copy));
  }
}

export class MockOperatorData implements OperatorDataSource {
  private approvals: PendingApproval[];
  private listeners = new Set<(e: ConsoleEvent) => void>();
  private extraTimeline = new Map<string, { ts: string; actor: string; event: string }[]>();

  constructor(
    private readonly feed: MockSourceFeed,
    private readonly clock: () => number = Date.now,
    private readonly latencyMs = 120,
  ) {
    this.approvals = seedState(clock()).approvals.filter((a) => a.request.incident_id === "INC-2041");
  }

  async snapshot(layoutId: string | null, signal?: AbortSignal): Promise<OperatorSnapshot> {
    if (this.latencyMs) await sleep(this.latencyMs, signal);
    const now = this.clock();
    const sre = seedState(now);
    const layout = LAYOUTS.find((l) => l.id === layoutId) ?? LAYOUTS[0];
    return structuredClone({
      generated_at: new Date(now).toISOString(),
      seat: { seat_id: "seat-cr2-d3", room: "Control room 2", desk: "Desk 3", display_name: "Asha Rao", role: "playout_lead" },
      multiviewer: { id: "MV-2", name: "MV-2", status: "live", synced_at: new Date(now - 2000).toISOString() },
      layout,
      layouts: LAYOUTS.map((l) => ({ id: l.id, name: l.name })),
      kill_switch_armed: true,
      approvals: this.approvals,
      bridges: sre.bridges.filter((b) => b.incident_id === "INC-2041"),
    });
  }

  async sourceDetail(sourceId: string, signal?: AbortSignal): Promise<SourceDetail> {
    if (this.latencyMs) await sleep(this.latencyMs, signal);
    const d = buildDetail(this.feed.current(), sourceId, this.clock());
    const key = sourceId.startsWith("CH-04") ? "CH-04" : sourceId;
    return structuredClone({ ...d, timeline: [...d.timeline, ...(this.extraTimeline.get(key) ?? [])] });
  }

  subscribe(onEvent: (e: ConsoleEvent) => void, onStatus?: (s: LinkStatus) => void): Unsubscribe {
    this.listeners.add(onEvent);
    onStatus?.("live");
    return () => this.listeners.delete(onEvent);
  }

  async decide(token: string, approved: boolean): Promise<void> {
    const pending = this.approvals.find((a) => a.token === token);
    if (!pending) throw new Error("That approval has expired or was already decided.");
    this.approvals = this.approvals.filter((a) => a.token !== token);
    const ts = new Date(this.clock()).toISOString();
    if (approved && pending.request.tool === "switch_encoder") {
      this.feed.update("CH-04-A", (s) => ({
        ...s,
        on_air: false,
        alarms: s.alarms.map((a) => ({ ...a, miva_note: "Off air; SREs fixing ENC-A2" })),
      }));
      this.feed.update("CH-04-B", (s) => ({ ...s, on_air: true }));
    }
    this.extraTimeline.set("CH-04", [
      { ts, actor: "Asha Rao", event: approved ? "Approved; CH-04 now on B" : "Rejected the switch to B" },
    ]);
    const event: ConsoleEvent = { type: "approval", incident_id: pending.request.incident_id, ts };
    this.listeners.forEach((l) => l(event));
  }
}

const ALARM_WORDS: Record<string, string> = {
  lipsync: "audio is out of sync with the picture",
  loudness: "loudness is above target",
  black: "the picture is black",
  freeze: "the picture is frozen",
  silence: "the audio is silent",
  subtitles: "subtitles are missing",
  no_signal: "there is no signal",
};

/** Canned, source-aware answers so the console can be demoed without the backend. */
export class MockOperatorChat implements MivaChat {
  constructor(
    private readonly feed: MockSourceFeed,
    private readonly wordDelayMs = 30,
  ) {}

  async *send(_h: ChatTurn[], text: string, signal?: AbortSignal, context?: ChatContext): AsyncIterable<ChatEvent> {
    const src = context?.source_id ? this.feed.current().find((s) => s.id === context.source_id) : undefined;
    const t = text.toLowerCase();
    let reply: string;
    if (!src) {
      const alarms = this.feed.current().filter((s) => s.alarms.length);
      reply = `${alarms.length} sources have alarms: ${alarms.map((s) => `${s.channel ?? s.id} ${s.name}`).join(", ")}. Tap one and ask me about it.`;
    } else if (/switch|move|go to b|failover/.test(t)) {
      reply = "That needs a playout lead's approval. It is in your approvals panel; you can tap Approve or say \"MIVA, approve\".";
    } else if (/compare|a and b|b side/.test(t) && src.channel) {
      const pair = this.feed.current().find((s) => s.channel === src.channel && s.id !== src.id);
      reply = `${src.id}: ${src.alarms.length ? src.alarms.map((a) => ALARM_WORDS[a.kind]).join(", ") : "clean"}. ${pair?.id}: ${pair?.alarms.length ? "has alarms" : "clean and in sync"}.`;
    } else if (src.alarms.length) {
      const a = src.alarms[0];
      const label = `${src.channel ?? src.id} ${src.name}${src.side ? ` ${src.side}` : ""}`;
      const first = sourceTimeline(src.id, Date.now())[0];
      const started = first ? ` It started when: ${first.event}.` : "";
      reply = `On ${label}, ${ALARM_WORDS[a.kind]}${a.value ? ` (${a.value})` : ""}.${started}${a.miva_note ? ` ${a.miva_note}.` : ""}`;
    } else {
      reply = `${src.channel ?? src.id} ${src.name}${src.side ? ` ${src.side}` : ""} is clean: no alarms, ${src.on_air ? "on air" : "not on air"}.`;
    }
    reply += " (Sample data: not connected to the backend yet.)";
    for (const word of reply.split(/(?<= )/)) {
      await sleep(this.wordDelayMs, signal);
      yield { type: "text", delta: word };
    }
    yield { type: "done" };
  }
}
