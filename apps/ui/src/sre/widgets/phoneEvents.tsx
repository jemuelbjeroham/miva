/**
 * The paired phone's events (temporary): what the phone events listener heard from the edge VM, on the live stream
 * (direct, low latency) and on Kafka (every event), each event once with the lanes it came on. Phone numbers are
 * masked; keypad digits are never shown. Event text is rendered as text.
 */
import type { CloudEvent, LaneStatus, PhoneEventItem } from "../../contracts";
import type { PhoneEvents } from "../../state/hooks";
import { plural } from "../../lib/format";

const LANE_LABEL: Record<LaneStatus, string> = { live: "Live", connecting: "Connecting…", down: "Down: retrying", off: "Off" };
const LANE_DOT: Record<LaneStatus, string> = { live: "la-live", connecting: "la-connecting", down: "la-offline", off: "" };
const LINK_LABEL = { live: null, connecting: "Connecting to MIVA…", offline: "MIVA unreachable: reconnecting" } as const;

/** "+919845001234" -> "•••• 1234"; nothing to mask -> null. */
export function maskNumber(n: unknown): string | null {
  if (typeof n !== "string" || !n) return null;
  const digits = n.replace(/\D/g, "");
  return digits.length > 4 ? `•••• ${digits.slice(-4)}` : "••••";
}

const str = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

function who(d: Record<string, unknown>): string {
  return str(d.name) ?? maskNumber(d.number) ?? "an unknown number";
}

const BY = { miva: "MIVA", phone: "the handset", remote: "the other side" } as Record<string, string>;
const ENDED = { hung_up_by_miva: "MIVA hung up", rejected_by_miva: "MIVA rejected it", ended: "ended" } as Record<string, string>;

/** One line per event, from code (never from the event's own text, except a failed command's error). */
export function describe(ev: CloudEvent): { text: string; detail: string | null; tone: "ok" | "warn" | "bad" | "info" } {
  const d = ev.data ?? {};
  const name = ev.type.replace(/^com\.miva\./, "").replace(/\.v\d+$/, "");
  const secs = (v: unknown) => (num(v) !== null ? `${num(v)} s` : null);
  switch (name) {
    case "phone.connected":
      return { text: "Phone connected", detail: [str(d.name), str(d.codec)].filter(Boolean).join(" · ") || null, tone: "ok" };
    case "phone.disconnected":
      return { text: "Phone disconnected", detail: d.reason === "requested" ? "MIVA asked" : "link lost", tone: d.reason === "requested" ? "info" : "bad" };
    case "audio.transport_changed":
      return { text: `Call audio ${str(d.state) ?? "changed"}`, detail: str(d.codec), tone: "info" };
    case "call.incoming":
      return { text: `Incoming call from ${who(d)}`, detail: d.known_contact ? "a contact" : null, tone: "warn" };
    case "call.waiting":
      return { text: `Call waiting from ${who(d)}`, detail: null, tone: "warn" };
    case "call.dialing":
      return { text: `Dialling ${who(d)}`, detail: `by ${BY[String(d.initiated_by)] ?? "?"}`, tone: "info" };
    case "call.alerting":
      return { text: "Ringing at the other end", detail: null, tone: "info" };
    case "call.active":
      return { text: "Call connected", detail: `answered by ${BY[String(d.answered_by)] ?? "?"}`, tone: "ok" };
    case "call.held":
      return { text: "Call on hold", detail: null, tone: "info" };
    case "call.resumed":
      return { text: "Call resumed", detail: null, tone: "ok" };
    case "call.ended":
      return {
        text: `Call ended: ${ENDED[String(d.reason)] ?? "ended"}`,
        detail: d.answered ? `talked ${secs(d.duration_s) ?? "?"}` : "never connected",
        tone: "info",
      };
    case "call.missed":
      return { text: `Missed call from ${who(d)}`, detail: secs(d.ring_duration_s) ? `rang ${secs(d.ring_duration_s)}` : null, tone: "bad" };
    case "call.dtmf_sent": {
      const n = str(d.digits)?.length ?? 0;
      return { text: "Keys pressed on the call", detail: `${n} ${plural(n, "key")}`, tone: "info" };
    }
    case "command.failed":
      return { text: `${str(d.command) ?? "A command"} failed`, detail: str(d.error), tone: "bad" };
    case "contacts.synced":
      return { text: "Contacts synced", detail: num(d.count) !== null ? `${d.count} contacts` : null, tone: "info" };
    case "history.synced":
      return { text: "Call history synced", detail: Array.isArray(d.types) ? d.types.join(", ") : null, tone: "info" };
    default:
      return { text: name, detail: null, tone: "info" };
  }
}

const TONE = { ok: "var(--ok)", warn: "var(--warn)", bad: "var(--bad)", info: "var(--accent)" };

function hms(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "--:--:--" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
}

function subjectLabel(subject: string): string {
  return subject.startsWith("call/c-") ? `call ${subject.slice(7, 13)}` : subject;
}

function Lane({ label, status }: { label: string; status: LaneStatus | undefined }) {
  const s = status ?? "off";
  return (
    <span className="pe-lane">
      <span className={`la-dot ${LANE_DOT[s]}`} aria-hidden />
      <span>{label}</span>
      <b className={s === "down" ? "tone-bad" : ""}>{LANE_LABEL[s]}</b>
    </span>
  );
}

function Row({ item }: { item: PhoneEventItem }) {
  const { text, detail, tone } = describe(item.event);
  return (
    <li className="feed-item">
      <span className="mono faint feed-time">{hms(item.event.time)}</span>
      <span className="feed-rail" aria-hidden>
        <span className="feed-dot" style={{ background: TONE[tone] }} />
      </span>
      <span className="feed-body">
        <span>
          <b>{text}</b>
          {detail && <span className="muted"> · {detail}</span>}
        </span>
        <span className="pe-meta small">
          <span className="mono faint">
            {subjectLabel(item.event.subject)} #{item.event.seq}
          </span>
          {item.lanes.map((l) => (
            <span key={l} className={`pill ${l === "direct" ? "tone-info" : "pill-quiet"}`} title={l === item.lanes[0] ? "heard here first" : "the same event, again"}>
              {l === "direct" ? "Direct" : "Kafka"}
            </span>
          ))}
          {item.latency_ms !== null && <span className="mono faint">{item.latency_ms} ms</span>}
        </span>
      </span>
    </li>
  );
}

export function PhoneEventsWidget({ items, stats, link, limit = 12 }: PhoneEvents & { limit?: number }) {
  const linkNote = LINK_LABEL[link];
  return (
    <div className="pe">
      <div className="pe-lanes small">
        <Lane label="Live stream" status={stats?.direct} />
        <Lane label="Kafka" status={stats?.kafka} />
      </div>
      {linkNote && <p className="small muted">{linkNote}</p>}
      {stats && (
        <p className="pe-counts small muted">
          <span>
            <b>{stats.direct_events}</b> first on the live stream
          </span>
          <span>
            <b>{stats.kafka_events}</b> first on Kafka
          </span>
          <span>
            <b>{stats.duplicates}</b> {plural(stats.duplicates, "copy", "copies")} dropped
          </span>
          <span className={stats.gaps_lost ? "tone-bad" : ""}>
            <b>{stats.gaps_lost}</b> lost{stats.gaps_open ? ` (${stats.gaps_open} awaited)` : ""}
          </span>
        </p>
      )}
      {!stats && link === "live" && <p className="small muted">The phone events listener has not reported yet.</p>}
      {!items.length ? (
        <p className="empty">No phone events yet. Calls, the Bluetooth link and syncs appear here as they happen.</p>
      ) : (
        <ol className="feed">
          {items.slice(0, limit).map((i) => (
            <Row key={i.event.id} item={i} />
          ))}
        </ol>
      )}
      {items.length > limit && (
        <p className="faint small">
          {items.length - limit} earlier {plural(items.length - limit, "event")}
        </p>
      )}
    </div>
  );
}
