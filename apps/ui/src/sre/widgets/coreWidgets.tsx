/** The built-in SRE widgets. Each renders from the snapshot only; writes go through the `decide` callback. */
import { useState } from "react";
import type { ConversationsProps } from "../../chat/ConversationsPanel";
import type { SreSnapshot } from "../../contracts";
import type { MivaActivity, PhoneCalls, PhoneControlsState, PhoneEvents } from "../../state/hooks";
import { age, clockDuration, compactSeconds, countdown, hhmm, initials, plural, signed } from "../../lib/format";
import { Video } from "../../ui/icons";
import { CHANNEL_STATE, RISK_LABEL, ROLE_LABEL, SEV_CLASS, SEV_RANK, STATUS_LABEL } from "./labels";

export interface WidgetCtx {
  snap: SreSnapshot;
  now: number;
  decide: (token: string, approved: boolean) => Promise<void>;
  /** This console's chats with MIVA (the conversations widget); absent where there is no chat. */
  chats?: ChatsWidgetProps;
  /** MIVA's live activity per incident (WS /activity/stream); absent: the snapshot's activity list. */
  activity?: MivaActivity;
  /** The paired phone's events (WS /phone/events/stream); absent: not available on this console. */
  phone?: PhoneEvents;
  /** The calls MIVA's caller agent is on (WS /phone/calls/stream); absent: not available on this console. */
  calls?: PhoneCalls;
  /** The phone's Bluetooth link and MIVA's auto-answer switch (backend /phone/controls); absent: not available. */
  controls?: PhoneControlsState;
}

export type ChatsWidgetProps = Omit<ConversationsProps, "heading">;

// ------------------------------------------------------------------ key figures
export function KpiTiles({ snap }: WidgetCtx) {
  const k = snap.kpis;
  const sev1Channels = snap.incidents.filter((i) => i.severity === "SEV1" && i.status !== "closed").map((i) => i.channel);
  const oldest = snap.approvals.reduce<number | null>((m, a) => {
    const t = Date.parse(a.expires_at);
    return m === null || t < m ? t : m;
  }, null);
  const tiles = [
    { label: "Open incidents", value: String(k.open_incidents), note: `${signed(k.open_incidents_delta)} in 6 h`, tone: "" },
    { label: "SEV1 active", value: String(k.sev1_active), note: sev1Channels[0] ?? "none", tone: k.sev1_active ? "t-bad" : "" },
    { label: "Live bridges", value: String(k.live_bridges), note: k.live_bridges ? "MIVA on all" : "none open", tone: "t-ok" },
    {
      label: "Waiting for approval",
      value: String(k.pending_approvals),
      note: oldest ? "next expires soon" : "nothing waiting",
      tone: k.pending_approvals ? "t-warn" : "",
    },
    { label: "Time to acknowledge", value: compactSeconds(k.mtta_seconds), note: `median, ${snap.range}`, tone: "" },
    {
      label: "Time to resolve",
      value: compactSeconds(k.mttr_seconds),
      note: `${k.mttr_delta_seconds <= 0 ? "−" : "+"}${compactSeconds(Math.abs(k.mttr_delta_seconds))} vs last period`,
      tone: "",
    },
  ];
  return (
    <div className="kpis">
      {tiles.map((t) => (
        <div className="kpi" key={t.label}>
          <span className="kpi-label">{t.label}</span>
          <span className="kpi-row">
            <span className={`kpi-value ${t.tone}`}>{t.value}</span>
            <span className="kpi-note">{t.note}</span>
          </span>
        </div>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ live bridges
const AVATAR_TONES = ["#F7C76E", "#6BE3BF", "#A6C4FF", "#FF9AA3", "#C9B6FF", "#7FE0F0"];

export function Bridges({ snap, now }: WidgetCtx) {
  const [copied, setCopied] = useState<string | null>(null);
  if (!snap.bridges.length) return <p className="empty">No bridges are open. MIVA opens one when an incident needs people.</p>;
  const copy = async (url: string) => {
    try {
      await navigator.clipboard.writeText(url);
      setCopied(url);
      setTimeout(() => setCopied(null), 1500);
    } catch {
      setCopied(null);
    }
  };
  return (
    <div className="stack">
      {snap.bridges.map((b) => {
        const people = b.participants.filter((p) => !p.is_miva).length;
        return (
          <article className="bridge" key={b.incident_id}>
            <div className="bridge-head">
              <span className="live" aria-hidden />
              <span className="mono id">{b.incident_id}</span>
              <span className={`pill ${SEV_CLASS[b.severity]}`}>{b.severity}</span>
              <span className="bridge-title">{b.title}</span>
              <span className="mono muted push" aria-label="Call length">
                {clockDuration(b.started_at, now)}
              </span>
            </div>
            <div className="bridge-people">
              <span className="avatars">
                {b.participants.map((p, i) => (
                  <span
                    key={`${p.display_name}-${i}`}
                    className={`avatar ${p.is_miva ? "avatar-miva" : ""}`}
                    style={p.is_miva ? undefined : { background: AVATAR_TONES[i % AVATAR_TONES.length] }}
                    title={p.display_name}
                  >
                    {p.is_miva ? "M" : initials(p.display_name)}
                  </span>
                ))}
              </span>
              <span className="muted small">
                {people} {plural(people, "person", "people")} + MIVA
              </span>
              <span className={`miva-state push st-${b.miva_state}`}>
                <span className="dot" aria-hidden />
                MIVA {b.miva_state}
              </span>
            </div>
            {b.last_utterance && (
              <p className="quote">
                <span className="muted">{b.last_utterance.speaker}:</span> {b.last_utterance.text}
              </p>
            )}
            <div className="actions">
              <a className="btn btn-primary" href={b.meet_url} target="_blank" rel="noreferrer">
                <Video /> Join in Meet
              </a>
              <button className="btn" type="button" onClick={() => copy(b.meet_url)}>
                {copied === b.meet_url ? "Copied" : "Copy link"}
              </button>
              <span className="mono faint push hide-sm">{b.meet_url.replace(/^https:\/\//, "")}</span>
            </div>
          </article>
        );
      })}
    </div>
  );
}

// ------------------------------------------------------------------ activity
const OUTCOME_TONE: Record<string, string> = {
  ok: "var(--accent)",
  info: "var(--accent)",
  pending_approval: "var(--warn)",
  failed: "var(--bad)",
  denied: "var(--bad)",
};

export function Activity({ snap }: WidgetCtx) {
  if (!snap.activity.length) return <p className="empty">MIVA hasn't done anything yet in this period.</p>;
  return (
    <ol className="feed">
      {snap.activity.slice(0, 8).map((a) => (
        <li key={a.id} className="feed-item">
          <span className="mono faint feed-time">{hhmm(a.ts)}</span>
          <span className="feed-rail" aria-hidden>
            <span className="feed-dot" style={{ background: OUTCOME_TONE[a.outcome] ?? "var(--accent)" }} />
          </span>
          <span className="feed-body">
            <span>
              <b>{a.agent}</b> {a.summary}
            </span>
            {(a.tool || a.detail) && (
              <span className="mono small muted">
                {[a.tool, a.outcome === "pending_approval" ? "waiting for approval" : null, a.detail].filter(Boolean).join(" · ")}
              </span>
            )}
          </span>
        </li>
      ))}
    </ol>
  );
}

// ------------------------------------------------------------------ incidents
export function openIncidents(snap: SreSnapshot) {
  return snap.incidents
    .filter((i) => i.status !== "closed")
    .sort((a, b) => SEV_RANK[a.severity] - SEV_RANK[b.severity] || Date.parse(a.created_at) - Date.parse(b.created_at));
}

export function Incidents(ctx: WidgetCtx) {
  const rows = openIncidents(ctx.snap).slice(0, 6);
  if (!rows.length) return <p className="empty">No open incidents.</p>;
  return (
    <div className="scroll">
      <table className="tbl">
        <thead>
          <tr>
            <th>Incident</th>
            <th>Sev</th>
            <th>Channel</th>
            <th>What is happening</th>
            <th>Status</th>
            <th>Owner</th>
            <th className="num">Age</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((i) => (
            <tr key={i.id}>
              <td className="mono id nowrap">{i.id}</td>
              <td>
                <span className={`pill ${SEV_CLASS[i.severity]}`}>{i.severity}</span>
              </td>
              <td className="nowrap">{i.channel}</td>
              <td className="wide">{i.summary}</td>
              <td className="nowrap soft">{STATUS_LABEL[i.status]}</td>
              <td className="nowrap soft">{i.owner}</td>
              <td className="mono num muted nowrap">{age(i.created_at, ctx.now)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ------------------------------------------------------------------ channels
export function Channels({ snap }: WidgetCtx) {
  return (
    <div className="channels">
      {snap.channels.map((c) => {
        const st = CHANNEL_STATE[c.state];
        return (
          <div className={`channel ch-${st.cls}`} key={c.id}>
            <span className="channel-top">
              <span className="mono">{c.id}</span>
              <span className={`shape shape-${st.cls}`} aria-hidden />
            </span>
            <span className="soft small">{c.name}</span>
            <span className={`small tone-${st.cls}`}>{c.reason ?? st.label}</span>
          </div>
        );
      })}
    </div>
  );
}

export function channelSummary(snap: SreSnapshot): string {
  const n = (s: string) => snap.channels.filter((c) => c.state === s).length;
  return `${n("on_air")} on air · ${n("degraded")} degraded · ${n("down")} down`;
}

// ------------------------------------------------------------------ trend
export function trendTitle(snap: SreSnapshot): string {
  const b = snap.opened_per_hour;
  if (!b.length || b.every((x) => !x.opened)) return "No incidents opened in this period";
  const peak = b.reduce((m, x) => (x.opened > m.opened ? x : m), b[0]);
  const unit = snap.range === "7d" ? "day" : "hour";
  const when = snap.range === "7d" ? new Date(peak.start).toLocaleDateString(undefined, { weekday: "long" }) : `${hhmm(peak.start)}`;
  return `Busiest ${unit}: ${peak.opened} opened at ${when}`;
}

export function Trend({ snap }: WidgetCtx) {
  const [hover, setHover] = useState<number | null>(null);
  const b = snap.opened_per_hour;
  const max = Math.max(1, ...b.map((x) => x.opened));
  const top = Math.max(2, Math.ceil(max / 2) * 2);
  const total = b.reduce((s, x) => s + x.opened, 0);
  const byMiva = snap.incidents.filter((i) => i.resolved_by_miva && i.resolved_at).length;
  const peakIdx = b.reduce((m, x, i) => (x.opened > b[m].opened ? i : m), 0);
  const label = (iso: string) =>
    snap.range === "7d" ? new Date(iso).toLocaleDateString(undefined, { weekday: "short" }) : hhmm(iso);
  const ticks = b.length > 1 ? [0, Math.floor(b.length / 2), b.length - 1] : [0];
  return (
    <div className="trend">
      <div className="trend-plot">
        <div className="trend-axis" aria-hidden>
          <span>{top}</span>
          <span>{top / 2}</span>
          <span>0</span>
        </div>
        <div className="trend-bars" role="img" aria-label={`Incidents opened per ${snap.range === "7d" ? "day" : "hour"}, ${total} in total`}>
          {b.map((x, i) => (
            <span
              key={x.start}
              className={`trend-bar ${i === peakIdx && x.opened ? "hot" : ""}`}
              style={{ height: `${Math.max((x.opened / top) * 100, 1.5)}%` }}
              onMouseEnter={() => setHover(i)}
              onMouseLeave={() => setHover(null)}
            >
              {hover === i && (
                <span className="tip">
                  {label(x.start)} · {x.opened} {plural(x.opened, "incident")}
                </span>
              )}
            </span>
          ))}
        </div>
        <span />
        <div className="trend-ticks">
          {ticks.map((t) => (
            <span key={t}>{t === b.length - 1 ? "now" : label(b[t].start)}</span>
          ))}
        </div>
      </div>
      <p className="muted small">
        {total} opened in the last {snap.range}; {byMiva} resolved by MIVA without a bridge.
      </p>
    </div>
  );
}

// ------------------------------------------------------------------ approvals
export function Approvals({ snap, now, decide }: WidgetCtx) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (!snap.approvals.length) return <p className="empty">Nothing is waiting for approval.</p>;
  const act = async (token: string, approved: boolean) => {
    setBusy(token);
    setError(null);
    try {
      await decide(token, approved);
    } catch (e) {
      setError((e as Error).message || "The decision did not go through.");
    } finally {
      setBusy(null);
    }
  };
  return (
    <div className="stack">
      {snap.approvals.map((a) => {
        const left = countdown(a.expires_at, now);
        const risk = RISK_LABEL[a.risk_tier];
        const roles = a.approver_roles.map((r) => ROLE_LABEL[r] ?? r.replace(/_/g, " ")).join(" or ");
        return (
          <div className="approval" key={a.token}>
            <div className="row-between">
              <span className={`pill ${risk.cls}`}>{risk.label}</span>
              <span className={`mono small ${left ? "tone-warn" : "faint"}`}>{left ? `expires ${left}` : "expired"}</span>
            </div>
            <span className="approval-title">{a.readback}</span>
            <span className="muted small">
              {a.request.requested_by}, for {a.request.incident_id} · needs {roles}
            </span>
            <div className="actions">
              <button className="btn btn-primary" type="button" disabled={!left || busy === a.token} onClick={() => act(a.token, true)}>
                Approve
              </button>
              <button className="btn" type="button" disabled={!left || busy === a.token} onClick={() => act(a.token, false)}>
                Reject
              </button>
            </div>
          </div>
        );
      })}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
