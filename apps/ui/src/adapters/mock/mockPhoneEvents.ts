/**
 * Sample-mode phone events: a call that rings, is answered by MIVA and ended, then a missed call, played out frame by
 * frame like the real listener (the direct lane first, Kafka a moment later). Numbers are fictional. Nothing leaves
 * the browser.
 */
import type { CloudEvent, PhoneEventFrame, PhoneEventItem, PhoneLane, PhoneListenerStats } from "../../contracts";
import type { LinkStatus, PhoneEventsStream, Unsubscribe } from "../ports";

interface Step {
  name: string;
  subject: string;
  data: Record<string, unknown>;
  direct: boolean; // also on the live stream (else Kafka only)
}

const CALL = { call_id: "c-5f2a91d07b3e", line: "call1" };
const MISSED = { call_id: "c-0b7e44c1a9d2", line: "call1" };

const SCRIPT: Step[] = [
  { name: "phone.connected.v1", subject: "phone", data: { phone: "00:…:55", name: "Sample Phone", codec: "CVSD" }, direct: true },
  { name: "call.incoming.v1", subject: `call/${CALL.call_id}`, data: { ...CALL, number: "+919845001234", name: "Asha Rao", known_contact: true }, direct: true },
  { name: "call.active.v1", subject: `call/${CALL.call_id}`, data: { ...CALL, answered_by: "miva" }, direct: true },
  { name: "call.dtmf_sent.v1", subject: `call/${CALL.call_id}`, data: { ...CALL, digits: "1" }, direct: false },
  { name: "call.ended.v1", subject: `call/${CALL.call_id}`, data: { ...CALL, reason: "hung_up_by_miva", duration_s: 42.5, answered: true }, direct: true },
  { name: "call.incoming.v1", subject: `call/${MISSED.call_id}`, data: { ...MISSED, number: "+919845002345", name: null, known_contact: false }, direct: true },
  { name: "call.ended.v1", subject: `call/${MISSED.call_id}`, data: { ...MISSED, reason: "ended", duration_s: 0, answered: false }, direct: true },
  { name: "call.missed.v1", subject: `call/${MISSED.call_id}`, data: { ...MISSED, number: "+919845002345", name: null, ring_duration_s: 18.2 }, direct: false },
  { name: "contacts.synced.v1", subject: "contacts", data: { count: 602 }, direct: false },
];

export class MockPhoneEvents implements PhoneEventsStream {
  private readonly frames: PhoneEventFrame[] = [];
  private readonly subs = new Set<(f: PhoneEventFrame) => void>();
  private timer: ReturnType<typeof setInterval> | null = null;
  private queue: PhoneEventFrame[];
  private readonly stats: PhoneListenerStats;

  /** `stepMs` 0: the whole script at once (tests). */
  constructor(
    private readonly now: () => number = Date.now,
    private readonly stepMs = 1200,
  ) {
    const t = new Date(now()).toISOString();
    this.stats = {
      started_at: t,
      updated_at: t,
      direct: "live",
      kafka: "live",
      direct_events: 0,
      kafka_events: 0,
      duplicates: 0,
      gaps_open: 0,
      gaps_lost: 0,
      last_event_at: null,
    };
    this.queue = this.script();
  }

  private script(): PhoneEventFrame[] {
    const seq = new Map<string, number>();
    const out: PhoneEventFrame[] = [];
    SCRIPT.forEach((s, i) => {
      const n = (seq.get(s.subject) ?? 0) + 1;
      seq.set(s.subject, n);
      const time = new Date(this.now() + i * 1000).toISOString();
      const event: CloudEvent = {
        specversion: "1.0",
        id: `sample-${i + 1}`,
        source: "miva-edge",
        type: `com.miva.${s.name}`,
        subject: s.subject,
        time,
        datacontenttype: "application/json",
        seq: n,
        data: s.data,
      };
      const first: PhoneLane = s.direct ? "direct" : "kafka";
      const item: PhoneEventItem = { event, lanes: [first], received_at: time, latency_ms: first === "direct" ? 38 : 220 };
      out.push({ type: "event", item });
      if (s.direct) out.push({ type: "lane", event_id: event.id, via: "kafka" });
    });
    return out;
  }

  private push(f: PhoneEventFrame): void {
    const s = this.stats;
    if (f.type === "event" && f.item) {
      if (f.item.lanes[0] === "direct") s.direct_events += 1;
      else s.kafka_events += 1;
      s.last_event_at = f.item.received_at;
    } else if (f.type === "lane") s.duplicates += 1;
    s.updated_at = new Date(this.now()).toISOString();
    const frame = { ...f, stats: { ...s } };
    this.frames.push(frame);
    this.subs.forEach((cb) => cb(frame));
  }

  private tick = () => {
    const next = this.queue.shift();
    if (next) this.push(next);
    else if (this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  };

  subscribe(onFrame: (f: PhoneEventFrame) => void, onStatus?: (s: LinkStatus) => void): Unsubscribe {
    this.frames.forEach(onFrame);
    this.subs.add(onFrame);
    onStatus?.("live");
    if (this.stepMs <= 0) while (this.queue.length) this.tick();
    else if (!this.timer && this.queue.length) this.timer = setInterval(this.tick, this.stepMs);
    return () => {
      this.subs.delete(onFrame);
      if (!this.subs.size && this.timer) {
        clearInterval(this.timer);
        this.timer = null;
      }
    };
  }
}
