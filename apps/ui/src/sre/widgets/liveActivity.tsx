/**
 * MIVA activity, live and per incident: what each agent is doing right now (triage, troubleshooting, the executor's
 * steps), newest first, with Approve / Reject on the executor's actions waiting for a person. Text from the feed is
 * rendered as text (summaries are code-built; details may quote tool output).
 */
import { useState } from "react";
import type { ActivityItem } from "../../contracts";
import type { MivaActivity } from "../../state/hooks";
import { age, countdown, hhmm, plural } from "../../lib/format";
import { RISK_LABEL, ROLE_LABEL } from "./labels";

export interface IncidentActivity {
  incident_id: string | null;
  items: ActivityItem[]; // newest first
  waiting: ActivityItem[]; // executor actions waiting for Approve / Reject (not settled yet)
  last: string; // ts of the newest item
  state: "waiting" | "working" | "done" | "stopped" | "idle";
}

const WORKING: ReadonlySet<ActivityItem["outcome"]> = new Set(["running"]);

/** Group the feed (oldest first, as it arrived) by incident: anything waiting for a person first, then the most
 * recently active. */
export function groupActivity(items: ActivityItem[]): IncidentActivity[] {
  const settled = new Set(items.map((i) => i.resolves).filter(Boolean) as string[]);
  const by = new Map<string, ActivityItem[]>();
  for (const it of items) {
    const k = it.incident_id ?? "";
    by.set(k, [...(by.get(k) ?? []), it]);
  }
  const groups = [...by.entries()].map(([k, list]): IncidentActivity => {
    const newest = [...list].reverse(); // the stream's arrival order is the true order (ids are opaque)
    const waiting = newest.filter((i) => i.approval && !settled.has(i.id));
    const top = newest[0];
    const executorEnd = newest.find((i) => i.agent === "Executor" && /^(plan run finished|nothing in the plan|stopped|handed back|execution cut off)/.test(i.summary));
    const state: IncidentActivity["state"] = waiting.length
      ? "waiting"
      : executorEnd && executorEnd === newest.find((i) => i.agent === "Executor")
        ? executorEnd.outcome === "ok" || executorEnd.outcome === "info"
          ? "done"
          : "stopped"
        : WORKING.has(top.outcome)
          ? "working"
          : "idle";
    return { incident_id: k || null, items: newest, waiting, last: top.ts, state };
  });
  return groups.sort((a, b) => Number(b.waiting.length > 0) - Number(a.waiting.length > 0) || b.last.localeCompare(a.last));
}

const TONE: Record<string, string> = {
  ok: "var(--accent)",
  info: "var(--accent)",
  running: "var(--accent)",
  pending_approval: "var(--warn)",
  failed: "var(--bad)",
  denied: "var(--bad)",
  rejected: "var(--bad)",
};

const STATE_PILL: Record<IncidentActivity["state"], { label: string; cls: string }> = {
  waiting: { label: "Waiting for you", cls: "tone-warn" },
  working: { label: "Working", cls: "tone-info" },
  done: { label: "Plan run", cls: "pill-quiet" },
  stopped: { label: "Stopped", cls: "pill-quiet" },
  idle: { label: "Idle", cls: "pill-quiet" },
};

const LINK_LABEL = { live: "Live", connecting: "Connecting…", offline: "Offline: reconnecting" } as const;

export function LiveActivity({ items, link, decide, now, perIncident = 5 }: MivaActivity & { now: number; perIncident?: number }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const groups = groupActivity(items);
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
    <div className="la">
      <p className="la-status small" aria-live="polite">
        <span className={`la-dot la-${link}`} aria-hidden />
        {LINK_LABEL[link]}
        {groups.length > 0 && <span className="faint"> · {groups.filter((g) => g.incident_id).length} {plural(groups.filter((g) => g.incident_id).length, "incident")}</span>}
      </p>
      {!groups.length && <p className="empty">MIVA hasn't done anything yet. Its agents' steps appear here as they happen.</p>}
      {groups.map((g) => (
        <section className={`la-incident ${g.waiting.length ? "la-waiting" : ""}`} key={g.incident_id ?? "none"} aria-label={g.incident_id ?? "Not tied to an incident"}>
          <header className="row-between">
            <span>
              <b className="mono">{g.incident_id ?? "Console requests"}</b>{" "}
              <span className={`pill ${STATE_PILL[g.state].cls}`}>{STATE_PILL[g.state].label}</span>
            </span>
            <span className="faint small">{age(g.last, now)} ago</span>
          </header>
          {g.waiting.map((w) => {
            const a = w.approval!;
            const left = countdown(a.expires_at, now);
            const risk = RISK_LABEL[a.risk_tier];
            const roles = a.approver_roles.map((r) => ROLE_LABEL[r] ?? r.replace(/_/g, " ")).join(" or ");
            return (
              <div className="approval la-approval" key={w.id}>
                <div className="row-between">
                  <span className={`pill ${risk.cls}`}>{risk.label}</span>
                  <span className={`mono small ${left ? "tone-warn" : "faint"}`}>{left ? `expires ${left}` : "expired"}</span>
                </div>
                <span className="approval-title">{a.readback}</span>
                <span className="muted small">
                  Executor, step {w.step} · needs {roles}
                </span>
                <div className="actions">
                  <button className="btn btn-primary" type="button" disabled={!left || busy === a.token} onClick={() => void act(a.token, true)}>
                    Approve
                  </button>
                  <button className="btn" type="button" disabled={!left || busy === a.token} onClick={() => void act(a.token, false)}>
                    Reject
                  </button>
                </div>
              </div>
            );
          })}
          <ol className="feed">
            {g.items.slice(0, perIncident).map((a) => (
              <li key={a.id} className="feed-item">
                <span className="mono faint feed-time">{hhmm(a.ts)}</span>
                <span className="feed-rail" aria-hidden>
                  <span className={`feed-dot ${a.outcome === "running" ? "la-pulse" : ""}`} style={{ background: TONE[a.outcome] ?? "var(--accent)" }} />
                </span>
                <span className="feed-body">
                  <span>
                    <b>{a.agent}</b> {a.summary}
                  </span>
                  {(a.tool || a.detail) && (
                    // an approval's readback is on its card already
                    <span className="mono small muted">{[a.tool, a.approval ? null : a.detail].filter(Boolean).join(" · ")}</span>
                  )}
                </span>
              </li>
            ))}
          </ol>
          {g.items.length > perIncident && (
            <p className="faint small">
              {g.items.length - perIncident} earlier {plural(g.items.length - perIncident, "step")}
            </p>
          )}
        </section>
      ))}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
