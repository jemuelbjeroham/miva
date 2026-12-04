/**
 * MIVA's notifications on the SRE console: a bell in the top bar (with the count of notices still open) that opens a
 * side panel with two tabs.
 *
 *   Notifications  what MIVA decided about the alarms it detected and the incidents it watches (TriageNotices.tsx
 *                  cards). [Dismiss all] settles every open notice the way MIVA decided it: an ambiguous one takes
 *                  its default answer, any other is dismissed and what MIVA did stands.
 *   History        what the signed-in person did (GET /me/history): their decisions, "Dismiss all" included, and
 *                  their approvals. [Revert] undoes a decision once (a dismissed notice opens again; same / new issue
 *                  swap); anything else offers [Ask MIVA], which puts the question to the console's MIVA chat.
 *
 * Who acted comes from the session on the backend. Alarm summaries are UNTRUSTED text, rendered as text.
 * Logs carry notice ids, counts and actions, never summaries.
 */
import { useEffect, useState } from "react";
import type { TriageNotice, UserActivity } from "../contracts";
import { hhmm } from "../lib/format";
import { errorMessage } from "../lib/log";
import { useAdapters, useLog } from "../state/adapters";
import { useMyHistory, useTriage } from "../state/hooks";
import { Bell, Close } from "../ui/icons";
import { NoticeCard } from "./TriageNotices";

export type NotificationsTab = "notifications" | "history";

/** The top-bar bell: how many notices are still open, and how many of them need a person. */
export function NotificationsBell({ notices, open, onToggle }: { notices: TriageNotice[] | null; open: boolean; onToggle: () => void }) {
  const waiting = (notices ?? []).filter((n) => n.status === "open");
  const asks = waiting.filter((n) => n.kind === "ambiguous").length;
  const label = waiting.length
    ? `Notifications: ${waiting.length} open${asks ? `, ${asks} need${asks === 1 ? "s" : ""} you` : ""}`
    : "Notifications";
  return (
    <button type="button" className={`btn btn-icon bell${open ? " bell-on" : ""}`} aria-label={label} aria-expanded={open} aria-controls="notifications" title={label} onClick={onToggle}>
      <Bell />
      {waiting.length > 0 && (
        <span className={`bell-badge${asks ? " bell-badge-ask" : ""}`} aria-hidden>
          {waiting.length > 99 ? "99+" : waiting.length}
        </span>
      )}
    </button>
  );
}

interface PanelProps {
  now: number;
  tab: NotificationsTab;
  onTab: (t: NotificationsTab) => void;
  onClose: () => void;
  onAskMiva: (prompt: string) => void;
  triage: ReturnType<typeof useTriage>;
}

export function NotificationsPanel({ now, tab, onTab, onClose, onAskMiva, triage }: PanelProps) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <aside id="notifications" className="notif" role="dialog" aria-label="Notifications">
      <div className="notif-head">
        <div className="seg" role="tablist" aria-label="Notifications or history">
          <button type="button" role="tab" aria-selected={tab === "notifications"} className={tab === "notifications" ? "on" : ""} onClick={() => onTab("notifications")}>
            Notifications
          </button>
          <button type="button" role="tab" aria-selected={tab === "history"} className={tab === "history" ? "on" : ""} onClick={() => onTab("history")}>
            History
          </button>
        </div>
        <button type="button" className="btn btn-icon push" aria-label="Close notifications" onClick={onClose}>
          <Close />
        </button>
      </div>
      {tab === "notifications" ? <NoticesTab now={now} triage={triage} onHistory={() => onTab("history")} /> : <HistoryTab onAskMiva={onAskMiva} />}
    </aside>
  );
}

function NoticesTab({ now, triage, onHistory }: { now: number; triage: PanelProps["triage"]; onHistory: () => void }) {
  const { sre } = useAdapters();
  const log = useLog();
  const { data, error, refresh } = triage;
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const open = (data ?? []).filter((n) => n.status === "open");
  const earlier = (data ?? []).filter((n) => n.status === "resolved").slice(0, 10);

  const dismissAll = async () => {
    setBusy(true);
    setFailed(null);
    setDone(null);
    log.info("triage.dismiss_all", { open: open.length });
    try {
      const r = await sre.dismissAllTriage();
      log.info("triage.dismissed_all", { decided: r.decided.length, skipped: r.skipped.length });
      setDone(
        `Settled ${r.decided.length} ${r.decided.length === 1 ? "notice" : "notices"} the way MIVA decided` +
          (r.skipped.length ? `; ${r.skipped.length} could not be settled.` : "."),
      );
      refresh();
    } catch (e) {
      log.warn("triage.dismiss_all_failed", { error: errorMessage(e) });
      setFailed((e as Error).message || "That did not go through.");
    } finally {
      setBusy(false);
    }
  };

  if (error) return <p className="error" role="alert">Could not load MIVA's notices: {error}</p>;
  return (
    <div className="notif-body">
      <div className="notif-bar">
        <span className="small muted">{open.length ? `${open.length} open` : "Nothing open"}</span>
        <button type="button" className="btn push" disabled={busy || open.length === 0} onClick={() => void dismissAll()}>
          {busy ? "Dismissing…" : "Dismiss all"}
        </button>
      </div>
      <p className="small faint">Dismiss all accepts MIVA's decision on each one. Changed your mind? Revert it from History.</p>
      {done && (
        <p className="small tone-ok" role="status">
          {done}{" "}
          <button type="button" className="linkish" onClick={onHistory}>
            Open history
          </button>
        </p>
      )}
      {failed && (
        <p className="error" role="alert">
          {failed}
        </p>
      )}
      {data === null ? (
        <p className="small muted">Loading…</p>
      ) : (
        <>
          {open.length > 0 && (
            <ul className="tri-list" aria-label="Open notifications">
              {open.map((n) => (
                <NoticeCard key={n.id} n={n} now={now} onDone={refresh} />
              ))}
            </ul>
          )}
          {earlier.length > 0 && (
            <>
              <h3 className="panel-h">Earlier</h3>
              <ul className="tri-list" aria-label="Earlier notifications">
                {earlier.map((n) => (
                  <NoticeCard key={n.id} n={n} now={now} onDone={refresh} />
                ))}
              </ul>
            </>
          )}
          {open.length === 0 && earlier.length === 0 && <p className="small muted">MIVA has nothing to tell you yet.</p>}
        </>
      )}
    </div>
  );
}

const VIA: Record<UserActivity["via"], string> = { button: "", dismiss_all: "Dismiss all", revert: "Revert" };

/** The question "Ask MIVA" puts to the console chat: ids and what was done, built here, not from the summary. */
export function askPrompt(a: UserActivity): string {
  if (a.kind === "approval") return `I ${a.action} ${a.tool ?? "an action"} earlier. Can you check how that went and whether it needs undoing?`;
  const what = a.via === "dismiss_all" ? "accepted your decision on it with Dismiss all" : `chose "${a.action}" on it`;
  return `Please check notice ${a.notice_id}${a.incident_id ? ` (${a.incident_id})` : ""}: I ${what}. Was that right, and what should we do now?`;
}

function HistoryTab({ onAskMiva }: { onAskMiva: (prompt: string) => void }) {
  const { sre } = useAdapters();
  const log = useLog();
  const { data, error, refresh } = useMyHistory();
  const [busy, setBusy] = useState<string | null>(null);
  const [failed, setFailed] = useState<{ id: string; text: string } | null>(null);

  const revert = async (a: UserActivity) => {
    if (!a.notice_id) return;
    setBusy(a.id);
    setFailed(null);
    log.info("triage.revert", { notice_id: a.notice_id });
    try {
      await sre.revertTriage(a.notice_id);
      log.info("triage.reverted", { notice_id: a.notice_id });
      refresh();
    } catch (e) {
      log.warn("triage.revert_failed", { notice_id: a.notice_id, error: errorMessage(e) });
      setFailed({ id: a.id, text: (e as Error).message || "That did not go through." });
    } finally {
      setBusy(null);
    }
  };

  if (error) return <p className="error" role="alert">Could not load your history: {error}</p>;
  if (data === null) return <p className="small muted">Loading…</p>;
  if (!data.length) return <p className="small muted notif-body">Nothing yet. Your decisions on notices and approvals show up here.</p>;
  return (
    <ul className="hist notif-body" aria-label="Your history">
      {data.map((a) => (
        <li key={a.id} className={`hist-item${a.reverted_at ? " hist-undone" : ""}`} aria-label={`${a.kind === "approval" ? "Approval" : "Decision"} at ${hhmm(a.ts)}`}>
          <div className="row-between">
            <span className="small faint mono">{hhmm(a.ts)}</span>
            <span className="actions">
              {VIA[a.via] && <span className="pill pill-quiet">{VIA[a.via]}</span>}
              {a.reverted_at && <span className="pill pill-quiet">Reverted {hhmm(a.reverted_at)}</span>}
            </span>
          </div>
          <p className="hist-text">{a.summary}</p>
          <div className="actions">
            {a.revertible && !a.reverted_at && (
              <button type="button" className="btn" disabled={busy !== null} onClick={() => void revert(a)}>
                {busy === a.id ? "…" : "Revert"}
              </button>
            )}
            {a.kind !== "triage_revert" && (
              <button type="button" className="btn" onClick={() => onAskMiva(askPrompt(a))}>
                Ask MIVA
              </button>
            )}
          </div>
          {failed?.id === a.id && (
            <p className="error" role="alert">
              {failed.text}
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}
