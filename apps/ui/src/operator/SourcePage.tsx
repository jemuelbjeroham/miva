import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import type { ChatContext, SourceState } from "../contracts";
import { useAdapters } from "../state/adapters";
import { useApprovalDecider, useConversation, useNow, useOperatorSnapshot, useSourceDetail, useSources, useVoice } from "../state/hooks";
import { hhmm } from "../lib/format";
import { ArrowLeft, Mic, Send, Square } from "../ui/icons";
import { OffsetChart } from "./OffsetChart";
import { ApprovalCard, OperatorTopBar } from "./panels";
import { SourceTile } from "./SourceTile";
import { ALARM_NAME, sourceLabel } from "./wall";

const ACTOR_TONE: Record<string, string> = { MIVA: "var(--accent)", Probe: "var(--bad)", Monitor: "var(--warn)" };

function headline(s: SourceState, pair: SourceState | null): { title: string; sub: string } {
  const a = s.alarms[0];
  const label = sourceLabel(s);
  const title = a
    ? a.kind === "lipsync" && a.value
      ? `${label}: audio ${a.value.replace("+", "")} late`
      : `${label}: ${ALARM_NAME[a.kind]}${a.value ? ` ${a.value}` : ""}`
    : `${label} is clean`;
  const parts: string[] = [];
  if (pair) {
    const pairState = pair.alarms.length ? "has alarms too" : "is clean";
    parts.push(pair.on_air ? `${pair.side} is on air and ${pairState}.` : `${pair.side} ${pairState} and standing by.`);
  }
  if (a?.miva_note) parts.push(`MIVA: ${a.miva_note}.`);
  return { title, sub: parts.join(" ") };
}

function Readouts({ s }: { s: SourceState }) {
  const m = s.metrics;
  const lip = m.lipsync_ms;
  const rows: [string, string, string, string][] = [
    ["Lip-sync", lip === null ? "—" : `${lip > 0 ? "+" : ""}${lip} ms`, lip !== null && Math.abs(lip) > 45 ? "out of tolerance" : lip === null ? "" : "in sync", lip !== null && Math.abs(lip) > 45 ? "tone-bad" : "tone-ok"],
    ["Loudness", m.loudness_lufs === null ? "—" : `${m.loudness_lufs} LUFS`, m.loudness_lufs !== null && m.loudness_lufs > -18 ? "above target" : "ok", m.loudness_lufs !== null && m.loudness_lufs > -18 ? "tone-warn" : ""],
    ["Picture", m.video_format ?? "no signal", s.alarms.some((x) => ["black", "freeze", "no_signal"].includes(x.kind)) ? "alarm" : "ok", ""],
    ["Encoder", m.encoder ?? "—", "", ""],
  ];
  return (
    <dl className="readouts">
      {rows.map(([k, v, flag, tone]) => (
        <div key={k} className="readout">
          <dt className="muted">{k}</dt>
          <dd className={`mono ${tone}`}>{v}</dd>
          <dd className={`small ${tone || "faint"}`}>{flag}</dd>
        </div>
      ))}
    </dl>
  );
}

/** One source in focus: its pair, readings, history, and a MIVA thread scoped to it. */
export function SourcePage({ sourceId, readOnly = false }: { sourceId: string; readOnly?: boolean }) {
  const adapters = useAdapters();
  const now = useNow(1000);
  const { byId, link } = useSources();
  const snap = useOperatorSnapshot(null);
  const detail = useSourceDetail(sourceId);
  const s = byId.get(sourceId);
  const pair = detail.data?.pair_id ? (byId.get(detail.data.pair_id) ?? null) : null;

  const context: ChatContext = useMemo(
    () => ({ console: "operator", source_id: sourceId, ...(detail.data?.incident_id ? { incident_id: detail.data.incident_id } : {}) }),
    [sourceId, detail.data?.incident_id],
  );
  const chat = useConversation("operator", context); // the operator console's conversation, scoped to this source
  const voice = useVoice((t) => chat.addTurn(t));
  useEffect(() => {
    adapters.voice.setContext(context);
  }, [adapters.voice, context]);
  const [draft, setDraft] = useState("");
  const thread = useRef<HTMLDivElement>(null);
  useEffect(() => {
    thread.current?.scrollTo({ top: thread.current.scrollHeight });
  }, [chat.messages]);

  const decide = useApprovalDecider(adapters.operator);
  const approvals = (snap.data?.approvals ?? []).filter((a) => a.request.incident_id === detail.data?.incident_id);
  const head = s ? headline(s, pair) : null;
  const feeds = [s, pair].filter((x): x is SourceState => !!x).sort((a, b) => (a.side ?? "").localeCompare(b.side ?? ""));
  const labels = Object.fromEntries(feeds.map((f) => [f.id, f.side ?? f.id]));

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!draft.trim() || chat.busy) return;
    void chat.send(draft);
    setDraft("");
  };

  return (
    <div className="app op">
      <OperatorTopBar
        now={now}
        seat={snap.data?.seat ?? null}
        multiviewer={snap.data?.multiviewer ?? null}
        layoutName={null}
        sourcesLink={link}
        killSwitchArmed={snap.data?.kill_switch_armed ?? null}
        mock={adapters.mode === "mock"}
      >
        <a className="btn" href="#/operator">
          <ArrowLeft /> Back to the wall
        </a>
      </OperatorTopBar>

      <div className="focus-body">
        <main className="focus-main">
          <div className="title-row">
            <div className="title-block">
              <h1>{head?.title ?? (detail.error ? "Source not found" : "Loading the source…")}</h1>
              {head && <p className="lede">{head.sub}</p>}
              {detail.error && (
                <p className="error" role="alert">
                  {detail.error}
                </p>
              )}
            </div>
            {detail.data?.incident_id && <span className="pill s1 push">{detail.data.incident_id}</span>}
          </div>

          <div className="pair">
            {feeds.map((f) => (
              <section key={f.id} className="panel feed-card" aria-label={sourceLabel(f)}>
                <SourceTile source={f} now={now} big style={{ aspectRatio: "16 / 9", cursor: "default" }} />
                <Readouts s={f} />
              </section>
            ))}
          </div>

          <div className="focus-lower">
            <section className="panel" aria-label="Lip-sync offset">
              <h2 className="widget-title">Lip-sync offset, last 30 minutes</h2>
              <OffsetChart series={(detail.data?.history ?? []).filter((h) => h.metric === "lipsync_ms")} labels={labels} />
            </section>
            <section className="panel" aria-label="What happened on this source">
              <h2 className="widget-title">What happened on {s?.channel ?? sourceId}</h2>
              {!detail.data?.timeline.length && <p className="empty small">Nothing in the last hour.</p>}
              <ol className="feed">
                {detail.data?.timeline.map((e, i) => (
                  <li className="feed-item" key={i}>
                    <span className="mono faint feed-time">{hhmm(e.ts)}</span>
                    <span className="feed-rail" aria-hidden>
                      <span className="feed-dot" style={{ background: ACTOR_TONE[e.actor] ?? "var(--ok)" }} />
                    </span>
                    <span className="feed-body">
                      <span>
                        <b>{e.actor}</b> {e.event}
                      </span>
                    </span>
                  </li>
                ))}
              </ol>
            </section>
          </div>
        </main>

        <aside className="panel convo" aria-label={`Conversation with MIVA about ${s ? sourceLabel(s) : sourceId}`}>
          <div className="panel-title">
            <span className="miva-badge">M</span>
            <span className="convo-head">
              <h2 className="widget-title">MIVA · about {s ? sourceLabel(s) : sourceId}</h2>
              <span className="muted small">Voice and text in one thread</span>
            </span>
          </div>
          <div className="thread" ref={thread} aria-live="polite">
            {!chat.messages.length && <p className="empty small">Ask what's wrong, why it started, or what MIVA suggests. Tap Talk to ask out loud.</p>}
            {chat.messages.map((m) => (
              <div key={m.id} className={`msg ${m.role === "user" ? "msg-me" : "msg-miva"} ${m.error ? "msg-error" : ""}`}>
                <span className="who">{m.role === "user" ? (snap.data?.seat.display_name ?? "You") : "MIVA"}</span>
                {m.text || (m.streaming ? <span className="typing" aria-label="MIVA is replying" /> : null)}
              </div>
            ))}
          </div>
          {readOnly ? (
            <p className="readonly-note" role="note">
              Read-only: your role can watch the operator console. Use the SRE console to act.
            </p>
          ) : (
            <>
          {approvals.map((a) => <ApprovalCard key={a.token} approval={a} seat={snap.data?.seat ?? null} now={now} onDecide={decide} />)}
          <div className="chips">
            {(s?.alarms.length ? ["What's wrong?", "Why did it start?", ...(pair ? ["Compare A and B"] : [])] : ["Is it clean?"]).map((q) => (
              <button key={q} className="chip" type="button" onClick={() => void chat.send(q)} disabled={chat.busy}>
                {q}
              </button>
            ))}
          </div>
          <form className="composer composer-sm" onSubmit={submit}>
            <label htmlFor="focus-ask" className="sr-only">
              Message MIVA about this source
            </label>
            <input id="focus-ask" className="ask" type="text" autoComplete="off" placeholder={`Ask about ${s?.channel ?? sourceId}…`} value={draft} maxLength={2000} onChange={(e) => setDraft(e.target.value)} />
            {chat.busy ? (
              <button className="icon-btn icon-btn-lg" type="button" aria-label="Stop MIVA's reply" onClick={chat.stop}>
                <Square />
              </button>
            ) : (
              <button className="icon-btn icon-btn-lg" type="submit" aria-label="Send" disabled={!draft.trim()}>
                <Send />
              </button>
            )}
            <button className={`talk ${voice.active ? "talk-on" : ""}`} type="button" aria-pressed={voice.active} onClick={() => void voice.toggle()}>
              <Mic /> {voice.active ? "Stop" : "Talk"}
            </button>
          </form>
            </>
          )}
        </aside>
      </div>
    </div>
  );
}
