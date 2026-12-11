/**
 * The phone calls MIVA's caller agent is on: the call now (who, why, its live transcript, messages taken) and the
 * calls before it with their summaries. When a caller asks for the owner, `OwnerNeededBanner` shows across the
 * console with Take (you pick up the phone) and Busy (MIVA says you are unavailable and takes a message).
 * A form filled on the call (a call cue's voice: e.g. an issue report) shows as it fills, then as submitted.
 * Transcript text is what people said: rendered as text, never as markup. Numbers arrive masked.
 */
import { useEffect, useRef, useState } from "react";
import type { PhoneCallStatus, PhoneCallView, PhoneReport, PhoneTranscriptLine } from "../../contracts";
import type { PhoneCalls } from "../../state/hooks";

const STATUS: Record<PhoneCallStatus, { label: string; tone: string }> = {
  connecting: { label: "Connecting", tone: "pill-quiet" },
  talking: { label: "MIVA is talking", tone: "tone-info" },
  waiting_owner: { label: "Asking for you", tone: "tone-warn" },
  owner_taking: { label: "You're taking it", tone: "tone-ok" },
  ended: { label: "Ended", tone: "pill-quiet" },
};

function hm(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
}

function OwnerButtons({ call, reply }: { call: PhoneCallView; reply: PhoneCalls["reply"] }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (call.owner_reply) {
    return <span className="small muted">{call.owner_reply === "take" ? "You're taking it: pick up the phone." : "MIVA will say you're busy and take a message."}</span>;
  }
  const answer = async (d: "take" | "busy") => {
    setBusy(true);
    setError(await reply(call.session_id, d));
    setBusy(false);
  };
  return (
    <span className="pc-actions">
      <button className="btn btn-primary btn-sm" type="button" disabled={busy} onClick={() => answer("take")}>
        I'll take it
      </button>
      <button className="btn btn-sm" type="button" disabled={busy} onClick={() => answer("busy")}>
        I'm busy
      </button>
      {error && (
        <span className="error small" role="alert">
          {error}
        </span>
      )}
    </span>
  );
}

/** Across the console: a caller is asking for you. */
export function OwnerNeededBanner({ calls, reply }: Pick<PhoneCalls, "calls" | "reply">) {
  const asking = calls.filter((c) => c.status === "waiting_owner");
  if (!asking.length) return null;
  return (
    <div className="banner pc-banner" role="alert">
      {asking.map((c) => (
        <div key={c.session_id} className="pc-banner-row">
          <span>
            <b>{c.party}</b> is asking for you on the phone{c.owner_request ? `: ${c.owner_request}` : ""}
          </span>
          <OwnerButtons call={c} reply={reply} />
        </div>
      ))}
    </div>
  );
}

/** Follows the newest turn inside its own box only (never scrolls the page), and only while you are at the bottom. */
function Transcript({ lines }: { lines: PhoneTranscriptLine[] }) {
  const box = useRef<HTMLOListElement>(null);
  const pinned = useRef(true);
  useEffect(() => {
    const el = box.current;
    if (el && pinned.current) el.scrollTop = el.scrollHeight;
  }, [lines]);
  if (!lines.length) return <p className="empty small">Waiting for the first words…</p>;
  return (
    <ol
      className="pc-transcript"
      ref={box}
      onScroll={(e) => {
        const el = e.currentTarget;
        pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
      }}
    >
      {lines.map((l) => (
        <li key={l.turn} className={`pc-turn pc-${l.speaker}`}>
          <span className="pc-who">{l.speaker === "miva" ? "MIVA" : "Caller"}</span>
          <span className="pc-text">{l.text}</span>
        </li>
      ))}
    </ol>
  );
}

/** A call's form: each field as the caller gave it; required ones still missing are marked. */
function ReportCard({ report }: { report: PhoneReport }) {
  return (
    <section className="pc-report" aria-label={report.title}>
      <div className="pc-report-head">
        <b>{report.title}</b>
        <span className={`pill ${report.submitted ? "tone-ok" : "tone-info"}`}>{report.submitted ? "Submitted" : "Filling"}</span>
      </div>
      <dl>
        {report.fields.map((f) => (
          <div key={f.id} className={`pc-field${!f.value && f.required ? " pc-missing" : ""}`}>
            <dt>
              {f.label}
              {f.required && <span className="faint">*</span>}
            </dt>
            <dd>
              {f.value ?? <span className="faint">{f.required ? "needed" : "—"}</span>}
              {f.unclear && <span className="small muted"> · unclear: {f.unclear}</span>}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function CallNow({ call, lines, reply }: { call: PhoneCallView; lines: PhoneTranscriptLine[]; reply: PhoneCalls["reply"] }) {
  const s = STATUS[call.status];
  return (
    <section className="pc-now" aria-label={`Call with ${call.party}`}>
      <div className="pc-head">
        <span className="small muted">{call.direction === "incoming" ? "Incoming" : "Outgoing"}</span>
        <b>{call.party}</b>
        <span className={`pill ${s.tone}`}>{s.label}</span>
        <span className="mono faint small">since {hm(call.started_at)}</span>
      </div>
      {call.purpose && (
        <p className="small">
          <span className="muted">Message: </span>
          {call.purpose}
        </p>
      )}
      {call.status === "waiting_owner" && (
        <p className="pc-ask">
          <span>{call.owner_request ? `Asking for you: ${call.owner_request}` : "The caller is asking for you"}</span>
          <OwnerButtons call={call} reply={reply} />
        </p>
      )}
      <Transcript lines={lines} />
      {call.report && <ReportCard report={call.report} />}
      {call.messages.length > 0 && (
        <ul className="pc-messages small">
          {call.messages.map((m, i) => (
            <li key={i}>
              <b>Message{m.caller_name ? ` from ${m.caller_name}` : ""}:</b> {m.text}
              {m.callback && <span className="muted"> · call back {m.callback}</span>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function PhoneCallsWidget({ calls, lines, link, reply }: PhoneCalls) {
  const now = calls.find((c) => c.status !== "ended");
  const before = calls.filter((c) => c !== now).slice(0, 4);
  return (
    <div className="pc">
      {link !== "live" && <p className="small muted">{link === "connecting" ? "Connecting to MIVA…" : "MIVA unreachable: reconnecting"}</p>}
      {now ? <CallNow call={now} lines={lines[now.session_id] ?? []} reply={reply} /> : <p className="empty">No call right now. When MIVA places or answers a call, it shows here live.</p>}
      {before.length > 0 && (
        <ul className="pc-before">
          {before.map((c) => (
            <li key={c.session_id}>
              <span className="mono faint small">{hm(c.started_at)}</span>
              <span>
                <b>{c.party}</b>
                <span className="muted small"> · {c.direction}</span>
                {c.messages.length > 0 && <span className="pill tone-warn">{c.messages.length} message{c.messages.length > 1 ? "s" : ""}</span>}
                {c.report && <span className={`pill ${c.report.submitted ? "tone-ok" : "tone-warn"}`}>{c.report.submitted ? c.report.title : `${c.report.title}: not confirmed`}</span>}
              </span>
              <span className="small muted pc-summary">{c.summary ?? c.end_reason ?? ""}</span>
              {c.report && (
                <details className="pc-report-past">
                  <summary className="small">Show the form</summary>
                  <ReportCard report={c.report} />
                </details>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
