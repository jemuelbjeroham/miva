/**
 * MIVA's triage notices on the SRE console: what the duplicate check decided about an alarm MIVA detected, and what
 * the incident watcher saw on the incidents it keeps watching.
 *
 *   ignored    a duplicate of an open incident: attached to it as evidence. [Raise ticket] if MIVA got it wrong.
 *   opened     a new issue: incident + ticket opened. A provisional one (nobody answered in time) offers
 *              [Confirm new issue] (starts the bridge it held back) or [Same as INC-x] (merge it back).
 *   ambiguous  MIVA could not tell: [Same as INC-x] or [New issue]; it applies its default at the time shown.
 *   mitigated / relapsed / escalated / ticket_closed  from the watcher.
 *
 * Alarm and incident summaries are UNTRUSTED text: rendered as text, never as markup. Who pressed a button comes
 * from the session on the backend. Logs carry notice ids, kinds and actions only, never summaries.
 */
import { useState } from "react";
import type { TriageAction, TriageNotice } from "../contracts";
import { errorMessage } from "../lib/log";
import { hhmm } from "../lib/format";
import { useAdapters, useLog } from "../state/adapters";
import { useTriage } from "../state/hooks";

const KIND: Record<TriageNotice["kind"], { label: string; tone: string }> = {
  ignored: { label: "Ignored as a duplicate", tone: "tone-muted" },
  opened: { label: "New incident opened", tone: "tone-ok" },
  ambiguous: { label: "MIVA needs you", tone: "tone-warn" },
  mitigated: { label: "Mitigated", tone: "tone-ok" },
  relapsed: { label: "Fault is back", tone: "tone-crit" },
  escalated: { label: "Approval escalated", tone: "tone-warn" },
  ticket_closed: { label: "Ticket closed", tone: "tone-warn" },
};

export function actionLabel(n: TriageNotice, a: TriageAction): string {
  const other = n.match?.incident_id ?? "the open incident";
  if (a === "raise_ticket") return "Not a duplicate: raise ticket";
  if (a === "same") return n.kind === "opened" ? `Same as ${other}: merge` : `Same as ${other}`;
  if (a === "new") return n.kind === "opened" ? "Confirm new issue" : "New issue";
  return "Dismiss";
}

function NoticeCard({ n, now, onDone }: { n: TriageNotice; now: number; onDone: () => void }) {
  const { sre } = useAdapters();
  const log = useLog();
  const [busy, setBusy] = useState<TriageAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const k = KIND[n.kind];
  const decide = async (action: TriageAction) => {
    setBusy(action);
    setError(null);
    log.info("triage.decide", { notice_id: n.id, kind: n.kind, action });
    try {
      await sre.decideTriage(n.id, action);
      log.info("triage.decided", { notice_id: n.id, action });
      onDone();
    } catch (e) {
      log.warn("triage.failed", { notice_id: n.id, action, error: errorMessage(e) });
      setError((e as Error).message || "That did not go through.");
    } finally {
      setBusy(null);
    }
  };
  const secondsLeft = n.default_at ? Math.max(0, Math.round((Date.parse(n.default_at) - now) / 1000)) : null;
  return (
    <li className={`tri-card tri-${n.kind}${n.status === "resolved" ? " tri-done" : ""}`} aria-label={`${k.label}: ${n.id}`}>
      <div className="row-between">
        <div className="actions">
          <strong className={k.tone}>{k.label}</strong>
          {n.severity && <span className={`pill s${n.severity.slice(3)}`}>{n.severity}</span>}
          {n.channel && <span className="mono small">{n.channel}{n.side ? ` ${n.side}` : ""}</span>}
          {n.count > 1 && <span className="pill pill-quiet">×{n.count}</span>}
        </div>
        <span className="faint small">{hhmm(n.updated_at)}</span>
      </div>
      <p className="tri-summary">{n.summary}</p>
      {n.match && (
        <p className="small muted">
          {n.kind === "ignored" ? "Attached to" : "Closest open incident"} <span className="mono">{n.match.incident_id}</span>
          {n.match.ticket_id && <> · ticket <span className="mono">{n.match.ticket_id}</span></>} · {n.match.summary}
          {n.confidence !== null && <> · confidence {Math.round(n.confidence * 100)}%</>}
        </p>
      )}
      {n.incident_id && n.kind !== "ignored" && (
        <p className="small muted">
          Incident <span className="mono">{n.incident_id}</span>
          {n.ticket_id && <> · ticket <span className="mono">{n.ticket_id}</span></>}
        </p>
      )}
      {n.reasons.length > 0 && <p className="small faint">{n.reasons.slice(0, 2).join(" · ")}</p>}
      {n.status === "open" && n.default_action && secondsLeft !== null && (
        <p className="small tone-warn" role="note">
          If nobody answers, MIVA will treat it as “{actionLabel(n, n.default_action).toLowerCase()}” in {secondsLeft} s.
        </p>
      )}
      {n.status === "resolved" ? (
        <p className="small muted">
          {n.outcome}
          {n.decided_by && <> · by {n.decided_by === "miva:default" ? "MIVA (no answer in time)" : n.decided_by}</>}
        </p>
      ) : (
        <div className="actions tri-actions">
          {n.actions.map((a) => (
            <button
              key={a}
              type="button"
              className={a === "dismiss" ? "btn" : "btn btn-primary"}
              disabled={busy !== null}
              onClick={() => void decide(a)}
            >
              {busy === a ? "…" : actionLabel(n, a)}
            </button>
          ))}
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </li>
  );
}

/** The notices widget: open ones first (they need a person), then the most recent resolved ones. */
export function TriageNotices({ now = Date.now() }: { now?: number }) {
  const { data, error, refresh } = useTriage();
  if (error) return <p className="error banner" role="alert">Could not load MIVA's notices: {error}</p>;
  if (!data?.length) return null;
  const open = data.filter((n) => n.status === "open");
  const shown = [...open, ...data.filter((n) => n.status === "resolved").slice(0, 3)];
  const asks = open.filter((n) => n.kind === "ambiguous").length;
  return (
    <section className="widget tri-widget" role="region" aria-label="MIVA notices">
      <h2 className="widget-title">
        MIVA notices{asks > 0 && <span className="pill s2"> {asks} need{asks === 1 ? "s" : ""} you</span>}
      </h2>
      <ul className="tri-list">
        {shown.map((n) => (
          <NoticeCard key={n.id} n={n} now={now} onDone={refresh} />
        ))}
      </ul>
    </section>
  );
}
