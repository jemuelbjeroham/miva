/**
 * MIVA activity, live and per incident: which agent did what (miva_system, troubleshooting_agent, executor_agent,
 * meeting_manager, voice_agent, ...), newest first, with Approve / Reject on the executor's actions waiting for a
 * person. Only active incidents: a group goes away when its incident closes. "N earlier steps" opens the incident's
 * whole story. Text from the feed is rendered as text (summaries are code-built; details may quote tool output).
 */
import { useState } from "react";
import type { ActivityItem, IncidentRow } from "../../contracts";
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
const EXECUTOR = "executor_agent";
const STALE_MS = 30 * 60_000; // an incident the snapshot doesn't list: hidden once its last step is this old

const LEARNING = "learning_loop";

/** A closed incident stays this long after the learning loop finished (its last line is seen), then goes. */
export const LEARNED_LINGER_MS = 15_000;
/** A closed incident the learning loop never ran for (nothing reviewed to learn) goes this long after its last step. */
export const CLOSED_LINGER_MS = 3 * 60_000;

/** The learning loop's last word on this incident (ok: learned or linked; failed), if it finished. */
function learnedAt(g: IncidentActivity): number | null {
  const last = g.items.find((i) => i.agent === LEARNING); // newest first
  return last && (last.outcome === "ok" || last.outcome === "failed") ? Date.parse(last.ts) : null;
}

/** Only active incidents. A closed one (the snapshot says so) goes LEARNED_LINGER_MS after the learning loop finished
 * (it narrates after the close), or CLOSED_LINGER_MS after its last step when it never ran; one the snapshot doesn't
 * list yet stays while it is fresh (just opened), so a new incident never flickers out. Console requests (no
 * incident) always stay. */
export function activeGroups(groups: IncidentActivity[], incidents: IncidentRow[] | undefined, now: number): IncidentActivity[] {
  if (!incidents) return groups;
  const status = new Map(incidents.map((i) => [i.id, i.status]));
  return groups.filter((g) => {
    if (!g.incident_id) return true;
    const s = status.get(g.incident_id);
    if (!s) return now - Date.parse(g.last) < STALE_MS;
    if (s !== "closed") return true;
    const learned = learnedAt(g);
    return learned !== null ? now - learned < LEARNED_LINGER_MS : now - Date.parse(g.last) < CLOSED_LINGER_MS;
  });
}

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
    const executorEnd = newest.find((i) => i.agent === EXECUTOR && /^(plan run finished|nothing in the plan|stopped|handed back|execution cut off)/.test(i.summary));
    const state: IncidentActivity["state"] = waiting.length
      ? "waiting"
      : executorEnd && executorEnd === newest.find((i) => i.agent === EXECUTOR)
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

export function LiveActivity({
  items,
  link,
  decide,
  history,
  now,
  incidents,
  perIncident = 5,
}: MivaActivity & { now: number; incidents?: IncidentRow[]; perIncident?: number }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<Record<string, ActivityItem[] | "loading">>({});
  const groups = activeGroups(groupActivity(items), incidents, now);
  const toggle = async (id: string) => {
    if (open[id]) {
      setOpen(({ [id]: _, ...rest }) => rest);
      return;
    }
    setOpen((o) => ({ ...o, [id]: "loading" }));
    try {
      const all = await history(id);
      setOpen((o) => ({ ...o, [id]: all }));
    } catch (e) {
      setOpen(({ [id]: _, ...rest }) => rest);
      setError((e as Error).message || "The earlier steps could not be loaded.");
    }
  };
  /** The incident's whole story when opened (history + anything newer from the stream), newest first. */
  const shown = (g: IncidentActivity): ActivityItem[] => {
    const full = g.incident_id ? open[g.incident_id] : undefined;
    if (!Array.isArray(full)) return g.items.slice(0, perIncident);
    const seen = new Set(g.items.map((i) => i.id));
    return [...g.items, ...[...full].reverse().filter((i) => !seen.has(i.id))].sort((a, b) => b.ts.localeCompare(a.ts));
  };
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
        {groups.length > 0 && <span className="faint"> · {groups.filter((g) => g.incident_id).length} active {plural(groups.filter((g) => g.incident_id).length, "incident")}</span>}
      </p>
      {!groups.length && (
        <p className="empty">
          {items.length ? "No active incidents. Closed incidents leave this view." : "MIVA hasn't done anything yet. Its agents' steps appear here as they happen."}
        </p>
      )}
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
            {shown(g).map((a) => (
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
          {g.incident_id && (g.items.length > perIncident || open[g.incident_id]) && (
            <button
              className="link-btn small"
              type="button"
              aria-expanded={Array.isArray(open[g.incident_id])}
              disabled={open[g.incident_id] === "loading"}
              onClick={() => void toggle(g.incident_id!)}
            >
              {open[g.incident_id] === "loading"
                ? "Loading earlier steps…"
                : Array.isArray(open[g.incident_id])
                  ? "Show fewer steps"
                  : `${g.items.length - perIncident} earlier ${plural(g.items.length - perIncident, "step")}`}
            </button>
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
