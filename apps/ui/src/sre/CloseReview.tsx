/**
 * Close review: after MIVA's fix holds (the watcher saw the channel healthy), MIVA has written the fix to the ticket
 * and asks the SRE here, in a pop-up over the dashboard, whether the incident can be closed. The SRE edits the
 * incident's details and chooses:
 *   Close   -> the incident and its ticket are closed, and the details are learned (the learning loop).
 *   Monitor -> it stays open (mitigated) and watched; it is closed later from the "Under monitoring" bar here, or by
 *              asking MIVA in the chat.
 * When there was a bridge, the details are the meeting summary MIVA drafted; while MIVA is still in the call, Close
 * waits for that summary (the backend checks again).
 *
 * Detail text is partly model- and log-written (UNTRUSTED): rendered as form values, never as markup.
 * Logs carry ids, the action and the edited flag only, never the text.
 */
import { useEffect, useMemo, useState } from "react";
import type { CloseAction, CloseReviewItem } from "../contracts";
import { errorMessage } from "../lib/log";
import { hhmm, plural } from "../lib/format";
import { useAdapters, useLog } from "../state/adapters";
import { useCloseReviews } from "../state/hooks";
import { type Form, SummaryFields, fromForm, isEdited, toForm } from "./SummaryReview";

function CloseCard({ item, onDone, onHide }: { item: CloseReviewItem; onDone: (msg: string) => void; onHide?: () => void }) {
  const { sre } = useAdapters();
  const log = useLog();
  const initial = useMemo(() => toForm(item.details), [item.details]);
  const [form, setForm] = useState<Form>(initial);
  const [busy, setBusy] = useState<CloseAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const edited = isEdited(form, initial);
  const monitoring = item.status === "monitoring";
  const id = `close-${item.incident_id}`;

  const decide = async (action: CloseAction) => {
    const details = fromForm(form);
    if (typeof details === "string") {
      setError(details);
      return;
    }
    setBusy(action);
    setError(null);
    log.info("close_review.decide", { incident_id: item.incident_id, action, edited });
    try {
      const out = await sre.decideClose(item.incident_id, action, details);
      log.info("close_review.decided", { incident_id: item.incident_id, action, ticket_closed: out.ticket_closed });
      onDone(
        action === "close"
          ? `${item.incident_id} closed${out.ticket_closed && out.ticket_id ? `, ticket ${out.ticket_id} closed` : ""}.`
          : `${item.incident_id} kept under monitoring. Close it here or ask MIVA when you're ready.`,
      );
    } catch (e) {
      log.warn("close_review.failed", { incident_id: item.incident_id, action, error: errorMessage(e) });
      setError((e as Error).message || "That did not go through.");
    } finally {
      setBusy(null);
    }
  };

  return (
    <section
      className="widget close-card"
      role="dialog"
      aria-modal="false"
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-ask`}
    >
      <div className="row-between close-head">
        <div className="actions">
          {item.severity && <span className={`pill s${item.severity.slice(3)}`}>{item.severity}</span>}
          <span className="mono small">{item.incident_id}</span>
          {item.channel && <span className="muted small">{item.channel}</span>}
          {item.ticket_id && <span className="muted small">ticket {item.ticket_id}</span>}
        </div>
        {onHide && (
          <button className="link-btn" type="button" onClick={onHide}>
            Hide
          </button>
        )}
      </div>
      <h2 className="close-title" id={`${id}-title`}>
        {monitoring ? "Close this incident?" : "MIVA's fix is holding. Close the incident?"}
      </h2>
      <p className="muted small" id={`${id}-ask`}>
        {monitoring
          ? `Under monitoring${item.decided_by ? ` since ${item.decided_by} chose Monitor` : ""}. Review the details and close it when you are satisfied.`
          : `${item.channel ?? "The channel"} has been healthy${item.mitigated_at ? ` since ${hhmm(item.mitigated_at)}` : ""}. MIVA wrote the fix to the ticket. Review the details, then close it or keep it under monitoring.`}
      </p>
      {item.fix.length > 0 && (
        <div className="close-fix">
          <span className="sum-label">What was done</span>
          <ol className="close-steps">
            {item.fix.map((f, i) => (
              <li key={i} className="small">
                {f}
              </li>
            ))}
          </ol>
        </div>
      )}
      {item.source === "meeting" && (
        <p className="sum-note" role="note">
          These details are MIVA's summary of the bridge call. Closing approves them as edited.
        </p>
      )}
      {item.on_bridge && (
        <p className="sum-note" role="note">
          MIVA is still on the bridge. When the call ends she writes the meeting summary here; Close waits for it.
        </p>
      )}
      <SummaryFields id={id} form={form} setForm={setForm} />
      <div className="row-between sum-foot">
        <span className="muted small">Closing closes the ticket too, and MIVA learns from these details.</span>
        <div className="actions">
          {edited && (
            <button className="btn" type="button" disabled={busy !== null} onClick={() => (setForm(initial), setError(null))}>
              Undo edits
            </button>
          )}
          {!monitoring && (
            <button className="btn" type="button" disabled={busy !== null} onClick={() => void decide("monitor")}>
              {busy === "monitor" ? "Saving…" : "Monitor"}
            </button>
          )}
          <button
            className="btn btn-primary"
            type="button"
            disabled={busy !== null || item.on_bridge}
            title={item.on_bridge ? "MIVA is still on the bridge" : undefined}
            onClick={() => void decide("close")}
          >
            {busy === "close" ? "Closing…" : "Close"}
          </button>
        </div>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

/**
 * The pop-up: the first incident MIVA is asking about (pending), and a bar listing the ones under monitoring, each
 * with "Review and close". Renders nothing when there is nothing to ask and nothing monitored.
 */
export function CloseReview() {
  const { data, error, refresh } = useCloseReviews();
  const [open, setOpen] = useState<string | null>(null); // a monitored incident opened from the bar
  const [hidden, setHidden] = useState<Set<string>>(new Set()); // pending ones hidden for now (still in the bar)
  const [done, setDone] = useState<string | null>(null);
  useEffect(() => {
    if (!done) return;
    const t = setTimeout(() => setDone(null), 6000);
    return () => clearTimeout(t);
  }, [done]);

  if (error) return <p className="error banner" role="alert">Could not load close reviews: {error}</p>;
  const items = data ?? [];
  const pending = items.filter((i) => i.status === "pending" && !hidden.has(i.incident_id));
  const shown = (open && items.find((i) => i.incident_id === open)) || pending[0] || null;
  const waiting = items.filter((i) => i !== shown && (i.status === "monitoring" || hidden.has(i.incident_id)));
  const finish = (msg: string) => {
    setOpen(null);
    setDone(msg);
    refresh();
  };

  return (
    <>
      {(waiting.length > 0 || done) && (
        <div className="monitor-bar" role="region" aria-label="Incidents under monitoring">
          {done && (
            <span className="tone-ok small" role="status">
              {done}
            </span>
          )}
          {waiting.length > 0 && (
            <>
              <span className="small muted">
                {waiting.length} {plural(waiting.length, "incident")} {waiting.length === 1 ? "waits" : "wait"} to be closed:
              </span>
              {waiting.map((i) => (
                <button
                  key={i.incident_id}
                  className="chip"
                  type="button"
                  onClick={() => {
                    setHidden((h) => new Set([...h].filter((x) => x !== i.incident_id)));
                    setOpen(i.incident_id);
                  }}
                >
                  {i.incident_id}
                  {i.channel ? ` · ${i.channel}` : ""} · {i.status === "monitoring" ? "monitoring" : "asked"} · Review and close
                </button>
              ))}
            </>
          )}
        </div>
      )}
      {shown && (
        <div className="close-pop">
          {pending.length > 1 && !open && (
            <p className="faint small close-count">
              1 of {pending.length} incidents MIVA asks to close
            </p>
          )}
          <CloseCard
            key={`${shown.incident_id}-${shown.status}`}
            item={shown}
            onDone={finish}
            onHide={() => {
              if (open) setOpen(null);
              else setHidden((h) => new Set(h).add(shown.incident_id));
            }}
          />
        </div>
      )}
    </>
  );
}
