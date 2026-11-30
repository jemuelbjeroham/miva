import { useEffect, useState } from "react";
import type { FormField, ReportOutcome, TicketFormView } from "../contracts";

const LABELS: [FormField, string][] = [
  ["channel", "Channel"],
  ["side", "Side"],
  ["symptom", "What you see"],
  ["started", "Since"],
  ["on_air", "On air"],
  ["viewer_impact", "Viewers get"],
  ["tried", "Already tried"],
];
const STATUS: Record<TicketFormView["status"], { label: string; cls: string }> = {
  filling: { label: "MIVA is asking", cls: "pill-quiet" },
  confirming: { label: "Check and send", cls: "tone-warn" },
  sending: { label: "Sending…", cls: "pill-quiet" },
  sent: { label: "Sent", cls: "tone-ok" },
  cancelled: { label: "Cancelled", cls: "pill-quiet" },
  failed: { label: "Not sent", cls: "tone-bad" },
};

function Field(p: { field: FormField; label: string; value: string | undefined; locked: boolean; onEdit: (f: FormField, v: string) => void }) {
  const [draft, setDraft] = useState(p.value ?? "");
  useEffect(() => setDraft(p.value ?? ""), [p.value]);
  const commit = () => {
    const v = draft.trim();
    if (v && v !== (p.value ?? "")) p.onEdit(p.field, v);
  };
  return (
    <div className="tf-row">
      <label className="tf-label" htmlFor={`tf-${p.field}`}>
        {p.label}
      </label>
      <input
        id={`tf-${p.field}`}
        className={`field tf-input ${p.value ? "" : "tf-empty"}`}
        value={draft}
        placeholder={p.value ? "" : "MIVA will ask"}
        disabled={p.locked}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => e.key === "Enter" && (e.currentTarget as HTMLInputElement).blur()}
      />
    </div>
  );
}

function Outcome({ o }: { o: ReportOutcome }) {
  const sev = o.severity ?? "not rated yet";
  return (
    <div className="tf-outcome" role="status">
      {o.ticket_reused ? (
        <strong>Same issue as open ticket {o.ticket_id}: your report was added to it.</strong>
      ) : (
        <strong>
          Ticket {o.ticket_id} raised · {sev}
        </strong>
      )}
      <span className="muted small">
        {o.incident_id}
        {o.merged ? " (joined the open incident)" : ""}
        {o.related_tickets.length ? ` · linked to ${o.related_tickets.join(", ")}` : ""}
      </span>
      {o.ticket_url && (
        <a className="small" href={o.ticket_url} target="_blank" rel="noreferrer">
          Open the ticket
        </a>
      )}
    </div>
  );
}

/** The fault ticket MIVA fills in by asking the operator. Send / Cancel here count as the operator's answer. */
export function TicketCard(p: {
  form: TicketFormView;
  outcome: ReportOutcome | null;
  onConfirm: (accept: boolean) => Promise<void>;
  onEdit: (field: FormField, value: string) => Promise<void>;
  onDismiss: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { form, outcome } = p;
  const st = STATUS[form.status];
  const locked = form.status === "sending" || form.status === "sent";
  const act = async (accept: boolean) => {
    setBusy(true);
    setError(null);
    try {
      await p.onConfirm(accept);
    } catch (e) {
      setError((e as Error).message || "That did not go through.");
    } finally {
      setBusy(false);
    }
  };
  const edit = (f: FormField, v: string) => void p.onEdit(f, v).catch((e) => setError((e as Error).message || "Edit failed."));
  return (
    <section className={`panel tf ${form.status === "confirming" ? "approval-panel" : ""}`} aria-label="Fault ticket">
      <div className="panel-title">
        <h2 className="widget-title">Fault ticket</h2>
        <span className={`pill ${st.cls} push`}>{st.label}</span>
      </div>
      <div className="tf-fields">
        {LABELS.map(([f, label]) => (
          <Field key={f} field={f} label={label} value={form.values[f]} locked={locked} onEdit={edit} />
        ))}
      </div>
      {form.status === "filling" && form.missing.length > 0 && <span className="faint small">Answer MIVA, or type into the empty fields.</span>}
      {form.status === "confirming" && form.readback && <p className="approval-title">{form.readback}</p>}
      {form.status === "failed" && form.error && (
        <p className="error small" role="alert">
          Not sent: {form.error}. Nothing was raised.
        </p>
      )}
      {outcome && form.status === "sent" && <Outcome o={outcome} />}
      {error && (
        <p className="error small" role="alert">
          {error}
        </p>
      )}
      <div className="actions">
        {(form.status === "confirming" || form.status === "failed") && (
          <button className="btn btn-primary" type="button" disabled={busy} onClick={() => act(true)}>
            {form.status === "failed" ? "Send again" : "Send"}
          </button>
        )}
        {(form.status === "filling" || form.status === "confirming" || form.status === "failed") && (
          <button className="btn" type="button" disabled={busy} onClick={() => act(false)}>
            Cancel
          </button>
        )}
        {(form.status === "sent" || form.status === "cancelled") && (
          <button className="btn" type="button" onClick={p.onDismiss}>
            Close
          </button>
        )}
      </div>
      {form.status === "confirming" && <span className="faint small">Or say “yes, send it”.</span>}
    </section>
  );
}
