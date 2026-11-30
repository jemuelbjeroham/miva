import { useEffect, useRef, useState, type FormEvent } from "react";
import type { IncidentRow, WidgetSpec } from "../contracts";
import type { VoiceState } from "../adapters/ports";
import type { ChatMessageView } from "../state/hooks";
import { Close, Mic, Send, Square } from "../ui/icons";
import { CustomWidget } from "./widgets/CustomWidget";

interface Props {
  messages: ChatMessageView[];
  busy: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
  /** Close the conversation (the compaction agent describes it for the conversations widget). */
  onClear: () => void;
  /** The stored conversation on screen, if any (title from the compaction agent or a person). */
  conversationTitle?: string | null;
  /** Closing in progress: the description is being written. */
  closing?: boolean;
  voiceState: VoiceState;
  voiceDetail?: string;
  voiceActive: boolean;
  onTalk: () => void;
  suggestions: string[];
  placeholder?: string;
  /** "Asking about CH-04 Sports A": what the next question is about. */
  context?: { label: string; href?: string; onClear: () => void } | null;
  incidents?: IncidentRow[];
  now?: number;
  addedSpecIds?: ReadonlySet<string>;
  onAddWidget?: (spec: WidgetSpec) => void;
}

const VOICE_LABEL: Record<VoiceState, string> = {
  idle: "Ready",
  connecting: "Connecting",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "MIVA speaking",
  error: "Voice unavailable",
};

/** Always-visible bar at the bottom: text chat + push-to-talk with MIVA (the same agent, tools and approvals). */
export function MivaDock(p: Props) {
  const [draft, setDraft] = useState("");
  const [open, setOpen] = useState(true);
  const input = useRef<HTMLInputElement>(null);
  const tray = useRef<HTMLDivElement>(null);
  const status = p.busy && p.voiceState === "idle" ? "Thinking" : VOICE_LABEL[p.voiceState];

  useEffect(() => {
    tray.current?.scrollTo({ top: tray.current.scrollHeight });
  }, [p.messages]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!draft.trim() || p.busy) return;
    p.onSend(draft);
    setDraft("");
    setOpen(true);
  };

  return (
    <div className="dock" id="miva-dock">
      <div className="dock-inner">
        {open && p.messages.length > 0 && (
          <div className="tray" ref={tray} aria-live="polite">
            <div className="tray-head">
              <span className="tray-title">
                <span className="muted small">Conversation with MIVA</span>
                {p.conversationTitle && p.conversationTitle !== "New conversation" && <strong>{p.conversationTitle}</strong>}
              </span>
              <button className="icon-btn" type="button" aria-label="Hide conversation" onClick={() => setOpen(false)}>
                <Close />
              </button>
            </div>
            {p.messages.map((m) => (
              <div key={m.id} className={`msg ${m.role === "user" ? "msg-me" : "msg-miva"} ${m.error ? "msg-error" : ""}`}>
                {m.text || (m.streaming ? <span className="typing" aria-label="MIVA is replying" /> : null)}
                {m.widget && p.onAddWidget && (
                  <div className="draft">
                    <span className="draft-title">{m.widget.title}</span>
                    <CustomWidget spec={m.widget} incidents={p.incidents ?? []} now={p.now ?? Date.now()} />
                    <button
                      className="btn btn-primary"
                      type="button"
                      disabled={!!p.addedSpecIds?.has(m.widget.id)}
                      onClick={() => m.widget && p.onAddWidget?.(m.widget)}
                    >
                      {p.addedSpecIds?.has(m.widget.id) ? "On the dashboard" : "Add to dashboard"}
                    </button>
                  </div>
                )}
              </div>
            ))}
            <div className="tray-foot">
              <button className="link-btn" type="button" onClick={p.onClear} disabled={p.closing || p.busy}>
                {p.closing ? "Closing and summarising…" : "Close conversation"}
              </button>
              <span className="faint small">Closed chats are summarised in Conversations.</span>
            </div>
          </div>
        )}
        <div className="chips">
          {p.context && (
            <span className="ctx-chip">
              Asking about {p.context.label}
              {p.context.href && (
                <a href={p.context.href} className="ctx-link">
                  Open
                </a>
              )}
              <button type="button" aria-label="Stop asking about this source" onClick={p.context.onClear}>
                <Close size={12} />
              </button>
            </span>
          )}
          {!open && p.messages.length > 0 && (
            <button className="chip chip-accent" type="button" onClick={() => setOpen(true)}>
              Show conversation ({p.messages.length})
            </button>
          )}
          {p.suggestions.map((s) => (
            <button
              key={s}
              className="chip"
              type="button"
              onClick={() => {
                setDraft(s);
                input.current?.focus();
              }}
            >
              {s}
            </button>
          ))}
        </div>
        <form className="composer" onSubmit={submit}>
          <span className={`status st-${p.voiceState}`} title={p.voiceDetail}>
            <span className="dot" aria-hidden />
            {status}
          </span>
          <label htmlFor="ask-miva" className="sr-only">
            Message MIVA
          </label>
          <input
            id="ask-miva"
            ref={input}
            className="ask"
            type="text"
            autoComplete="off"
            placeholder={p.placeholder ?? "Ask MIVA, or describe a widget to add"}
            value={draft}
            maxLength={2000}
            onChange={(e) => setDraft(e.target.value)}
          />
          {p.busy ? (
            <button className="icon-btn icon-btn-lg" type="button" aria-label="Stop MIVA's reply" onClick={p.onStop}>
              <Square />
            </button>
          ) : (
            <button className="icon-btn icon-btn-lg" type="submit" aria-label="Send" disabled={!draft.trim()}>
              <Send />
            </button>
          )}
          <button
            className={`talk ${p.voiceActive ? "talk-on" : ""}`}
            type="button"
            aria-pressed={p.voiceActive}
            onClick={p.onTalk}
          >
            {p.voiceActive ? (
              <>
                <span className="wave" aria-hidden>
                  <span />
                  <span />
                  <span />
                  <span />
                  <span />
                </span>
                <span className="hide-sm">{VOICE_LABEL[p.voiceState]} · </span>tap to stop
              </>
            ) : (
              <>
                <Mic /> Talk to MIVA
              </>
            )}
          </button>
        </form>
        {p.voiceState === "error" && p.voiceDetail && (
          <p className="error small" role="alert">
            {p.voiceDetail}
          </p>
        )}
      </div>
    </div>
  );
}
