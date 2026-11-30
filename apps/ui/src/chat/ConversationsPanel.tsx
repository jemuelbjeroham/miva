import { useState, type FormEvent } from "react";
import type { ConversationInfo } from "../contracts";
import { age, plural } from "../lib/format";

export interface ConversationsProps {
  items: ConversationInfo[] | null;
  error: string | null;
  currentId: string | null;
  /** The chat on screen is being closed (the compaction agent is writing its description). */
  closingId?: string | null;
  now: number;
  onOpen: (id: string) => void;
  onRename: (id: string, title: string) => Promise<void>;
  onDelete: (id: string) => Promise<void>;
  /** Show the title row (false inside a widget frame that already has one). */
  heading?: boolean;
  limit?: number;
}

/**
 * The console's chats with MIVA. A closed chat shows the short description the compaction agent wrote; titles and
 * descriptions are untrusted text (rendered as text). Open continues a chat; rename and delete act on the backend.
 */
export function ConversationsPanel(p: ConversationsProps) {
  const list = (p.items ?? []).slice(0, p.limit ?? 12);
  return (
    // Inside a widget frame (heading=false) the frame is already the labelled region.
    <section className="conv-panel" aria-label={p.heading === false ? undefined : "Conversations with MIVA"}>
      {p.heading !== false && (
        <div className="panel-title">
          <h2 className="widget-title">Conversations with MIVA</h2>
          {p.items && <span className="faint small push">{p.items.length}</span>}
        </div>
      )}
      {p.error && (
        <p className="error small" role="alert">
          Conversations unavailable: {p.error}
        </p>
      )}
      {p.items === null && !p.error && <p className="faint small">Loading…</p>}
      {p.items?.length === 0 && (
        <p className="empty small">No conversations yet. Ask MIVA something below; closed chats are summarised here.</p>
      )}
      <ul className="conv-list">
        {list.map((c) => (
          <Row
            key={c.conversation_id}
            c={c}
            now={p.now}
            current={c.conversation_id === p.currentId}
            closing={c.conversation_id === p.closingId}
            onOpen={p.onOpen}
            onRename={p.onRename}
            onDelete={p.onDelete}
          />
        ))}
      </ul>
    </section>
  );
}

function Row({
  c,
  now,
  current,
  closing,
  onOpen,
  onRename,
  onDelete,
}: {
  c: ConversationInfo;
  now: number;
  current: boolean;
  closing: boolean;
  onOpen: (id: string) => void;
  onRename: (id: string, title: string) => Promise<void>;
  onDelete: (id: string) => Promise<void>;
}) {
  const [mode, setMode] = useState<"view" | "rename" | "delete">("view");
  const [draft, setDraft] = useState(c.title);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputId = `rename-${c.conversation_id}`;

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      setMode("view");
    } catch (e) {
      setError((e as Error).message || "That did not go through.");
    } finally {
      setBusy(false);
    }
  };
  const save = (e: FormEvent) => {
    e.preventDefault();
    const t = draft.trim();
    if (!t || t === c.title) return setMode("view");
    void run(() => onRename(c.conversation_id, t));
  };

  const status = closing
    ? { label: "Summarising…", cls: "tone-warn" }
    : current
      ? { label: "On screen", cls: "tone-info" }
      : c.status === "open"
        ? { label: "Open", cls: "pill-quiet" }
        : { label: "Closed", cls: "pill-quiet" };
  const description =
    c.description ?? (c.status === "open" ? `In progress · ${c.turns} ${plural(c.turns, "message")}` : "No description yet.");

  return (
    <li className={`conv ${current ? "conv-current" : ""}`}>
      {mode === "rename" ? (
        <form className="conv-rename" onSubmit={save}>
          <label htmlFor={inputId} className="sr-only">
            Conversation name
          </label>
          <input
            id={inputId}
            className="field"
            value={draft}
            maxLength={80}
            autoFocus
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => e.key === "Escape" && setMode("view")}
          />
          <button className="btn btn-primary" type="submit" disabled={busy || !draft.trim()}>
            Save
          </button>
          <button className="btn" type="button" onClick={() => setMode("view")}>
            Cancel
          </button>
        </form>
      ) : (
        <div className="conv-head">
          <button className="conv-title" type="button" onClick={() => onOpen(c.conversation_id)} title="Open this conversation">
            {c.title}
          </button>
          <span className={`pill ${status.cls}`}>{status.label}</span>
        </div>
      )}
      <p className="conv-desc">{description}</p>
      <div className="conv-meta">
        <span className="faint small">{age(c.updated_at, now)} ago</span>
        {mode === "delete" ? (
          <span className="conv-confirm" role="group" aria-label="Confirm delete">
            <span className="small">Delete this conversation?</span>
            <button className="btn btn-danger" type="button" disabled={busy} onClick={() => void run(() => onDelete(c.conversation_id))}>
              Delete
            </button>
            <button className="btn" type="button" onClick={() => setMode("view")}>
              Keep
            </button>
          </span>
        ) : (
          mode === "view" && (
            <span className="conv-actions">
              <button
                className="link-btn"
                type="button"
                onClick={() => {
                  setDraft(c.title);
                  setMode("rename");
                }}
                aria-label={`Rename ${c.title}`}
              >
                Rename
              </button>
              <button className="link-btn link-danger" type="button" onClick={() => setMode("delete")} aria-label={`Delete ${c.title}`}>
                Delete
              </button>
            </span>
          )
        )}
      </div>
      {error && (
        <p className="error small" role="alert">
          {error}
        </p>
      )}
    </li>
  );
}
