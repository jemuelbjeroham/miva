/**
 * Learning loop, SRE side: meeting summaries the summarizer drafted after a bridge call. The SRE reads the draft,
 * edits it in place if needed, and approves it. The approved text is stored on the incident and, when the incident
 * is closed, becomes knowledge the troubleshooting agent uses next time.
 *
 * Draft text is model-written from an untrusted transcript: it is rendered as form values, never as markup.
 * Logs carry ids, the edited flag and lengths only, never summary text.
 */
import { useMemo, useState } from "react";
import type { IncidentSummary, SummaryForReview } from "../contracts";
import { errorMessage } from "../lib/log";
import { hhmm, plural } from "../lib/format";
import { useAdapters, useLog } from "../state/adapters";
import { useSummaries } from "../state/hooks";

const LIMITS = { headline: 160, what_happened: 1500, impact: 500, root_cause: 600, resolution: 600, line: 300 };
const MAX_LINES = { what_worked: 8, follow_ups: 10 };

export interface Form {
  headline: string;
  what_happened: string;
  impact: string;
  root_cause: string;
  resolution: string;
  what_worked: string;
  follow_ups: string;
}

export function toForm(s: IncidentSummary): Form {
  return {
    headline: s.headline,
    what_happened: s.what_happened,
    impact: s.impact,
    root_cause: s.root_cause ?? "",
    resolution: s.resolution ?? "",
    what_worked: s.what_worked.join("\n"),
    follow_ups: s.follow_ups.join("\n"),
  };
}

const lines = (t: string) =>
  t
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);

/** Form -> IncidentSummary, or the first problem a person must fix (checked here; the backend checks again). */
export function fromForm(f: Form): IncidentSummary | string {
  if (!f.headline.trim()) return "The headline can't be empty.";
  if (!f.what_happened.trim()) return "Say what happened.";
  const worked = lines(f.what_worked);
  const follow = lines(f.follow_ups);
  if (worked.length > MAX_LINES.what_worked) return `Keep "what worked" to ${MAX_LINES.what_worked} lines.`;
  if (follow.length > MAX_LINES.follow_ups) return `Keep follow-ups to ${MAX_LINES.follow_ups} lines.`;
  if ([...worked, ...follow].some((l) => l.length > LIMITS.line)) return `Keep each line under ${LIMITS.line} characters.`;
  return {
    headline: f.headline.trim(),
    what_happened: f.what_happened.trim(),
    impact: f.impact.trim(),
    root_cause: f.root_cause.trim() || null,
    resolution: f.resolution.trim() || null,
    what_worked: worked,
    follow_ups: follow,
  };
}

export const isEdited = (form: Form, initial: Form) => (Object.keys(form) as (keyof Form)[]).some((k) => form[k] !== initial[k]);

/** The incident's details as an editable form (shared by the summary review and the close review). */
export function SummaryFields({ id, form, setForm }: { id: string; form: Form; setForm: (f: (prev: Form) => Form) => void }) {
  const field = (key: keyof Form, label: string, opts: { rows?: number; max?: number; hint?: string } = {}) => (
    <label className="sum-field" htmlFor={`${id}-${key}`}>
      <span className="sum-label">
        {label}
        {opts.hint && <span className="faint"> · {opts.hint}</span>}
      </span>
      {opts.rows ? (
        <textarea
          id={`${id}-${key}`}
          className="sum-input"
          rows={opts.rows}
          maxLength={opts.max}
          value={form[key]}
          onChange={(e) => setForm((f) => ({ ...f, [key]: e.target.value }))}
        />
      ) : (
        <input
          id={`${id}-${key}`}
          className="sum-input"
          maxLength={opts.max}
          value={form[key]}
          onChange={(e) => setForm((f) => ({ ...f, [key]: e.target.value }))}
        />
      )}
    </label>
  );
  return (
    <div className="sum-grid">
      <div className="sum-col">
        {field("headline", "Headline", { max: LIMITS.headline })}
        {field("what_happened", "What happened", { rows: 6, max: LIMITS.what_happened })}
        {field("impact", "Impact", { rows: 2, max: LIMITS.impact })}
      </div>
      <div className="sum-col">
        {field("root_cause", "Root cause", { rows: 2, max: LIMITS.root_cause, hint: "leave empty if not established" })}
        {field("resolution", "Resolution", { rows: 2, max: LIMITS.resolution })}
        {field("what_worked", "What worked", { rows: 3, hint: "one per line" })}
        {field("follow_ups", "Follow-ups", { rows: 3, hint: "one per line, with an owner" })}
      </div>
    </div>
  );
}

function SummaryCard({ item, onDone }: { item: SummaryForReview; onDone: () => void }) {
  const { sre } = useAdapters();
  const log = useLog();
  const initial = useMemo(() => toForm(item.draft), [item.draft]);
  const [form, setForm] = useState<Form>(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const edited = isEdited(form, initial);
  const id = `sum-${item.incident_id}`;

  const approve = async () => {
    const summary = fromForm(form);
    if (typeof summary === "string") {
      setError(summary);
      return;
    }
    setBusy(true);
    setError(null);
    log.info("summary.approve", { incident_id: item.incident_id, edited, chars: summary.what_happened.length });
    try {
      await sre.approveSummary(item.incident_id, summary);
      log.info("summary.approved", { incident_id: item.incident_id, edited });
      onDone();
    } catch (e) {
      log.warn("summary.failed", { incident_id: item.incident_id, error: errorMessage(e) });
      setError((e as Error).message || "The approval did not go through.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="widget sum-card" aria-label={`Meeting summary for ${item.incident_id}`}>
      <div className="row-between sum-head">
        <div className="actions">
          {item.severity && <span className={`pill s${item.severity.slice(3)}`}>{item.severity}</span>}
          <span className="mono small">{item.incident_id}</span>
          {item.channel && <span className="muted small">{item.channel}</span>}
          <span className="muted small">{item.issue}</span>
        </div>
        <span className="faint small">
          Drafted {hhmm(item.drafted_at)} from {item.utterances} transcript {plural(item.utterances, "line")}
        </span>
      </div>
      {item.source === "template" && (
        <p className="sum-note" role="note">
          No model was available, so this is a template from the incident timeline. Fill it in from the call before approving.
        </p>
      )}
      <SummaryFields id={id} form={form} setForm={setForm} />
      <div className="row-between sum-foot">
        <span className="muted small">
          Approved summaries are stored on the incident and, once it is closed, used to troubleshoot similar incidents.
        </span>
        <div className="actions">
          {edited && (
            <button className="btn" type="button" disabled={busy} onClick={() => (setForm(initial), setError(null))}>
              Undo edits
            </button>
          )}
          <button className="btn btn-primary" type="button" disabled={busy} onClick={() => void approve()}>
            {busy ? "Approving…" : edited ? "Approve with edits" : "Approve summary"}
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

/** Summaries waiting for review, above the dashboard. Renders nothing when the queue is empty. */
export function SummaryReview() {
  const { data, error, refresh } = useSummaries();
  if (error) return <p className="error banner" role="alert">Could not load meeting summaries: {error}</p>;
  if (!data?.length) return null;
  return (
    <div className="sum-queue" role="region" aria-label="Meeting summaries to review">
      <h2 className="widget-title">
        {data.length} meeting {plural(data.length, "summary", "summaries")} to review
      </h2>
      {data.map((item) => (
        <SummaryCard key={`${item.incident_id}-${item.drafted_at}`} item={item} onDone={refresh} />
      ))}
    </div>
  );
}
