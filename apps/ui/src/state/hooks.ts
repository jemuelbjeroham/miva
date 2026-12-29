import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  ActivityItem,
  ChatTurn,
  ConsoleKind,
  ConversationInfo,
  FormField,
  OperatorSnapshot,
  PendingAction,
  PhoneCallFrame,
  PhoneCallView,
  PhoneControls,
  PhoneEventFrame,
  PhoneEventItem,
  PhoneTranscriptLine,
  PhoneListenerStats,
  ReportOutcome,
  SummaryForReview,
  CloseReviewItem,
  TriageNotice,
  UserActivity,
  SourceDetail,
  SourceState,
  SreSnapshot,
  TicketFormView,
  TimeRange,
  VoiceApprovalResult,
  WidgetSpec,
} from "../contracts";
import type {
  ApprovalDecider,
  ChatState,
  ConsoleCards,
  ConsoleEvents,
  LinkStatus,
  StoredLayout,
  VoiceContext,
  VoiceState,
} from "../adapters/ports";
import { errorMessage, type Logger } from "../lib/log";
import { isWidgetSpec } from "../sre/widgets/customQuery";
import { DEFAULT_LAYOUT, sanitize } from "../sre/layout";
import { useAdapters, useLog } from "./adapters";

/** Re-render every `ms` (durations, countdowns). */
export function useNow(ms = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(t);
  }, [ms]);
  return now;
}

export interface LiveResource<T> {
  data: T | null;
  error: string | null;
  link: LinkStatus;
  refresh: () => void;
}

/** Log link changes (connecting → live → offline) once per change, not per render. */
function useLinkLog(log: Logger, what: string, link: LinkStatus) {
  const prev = useRef<LinkStatus | null>(null);
  useEffect(() => {
    if (prev.current === link) return;
    const from = prev.current;
    prev.current = link;
    if (from === null && link === "connecting") return;
    if (link === "offline") log.warn("link.offline", { what, from });
    else log.info("link.status", { what, status: link, from });
  }, [log, what, link]);
}

/**
 * Load something, then refetch (debounced) whenever the backend pushes an event. `what` names it in the logs
 * (`load.ok` debug with timing, `load.failed` warn).
 */
export function useLiveResource<T>(
  what: string,
  load: (signal: AbortSignal) => Promise<T>,
  subscribe: ConsoleEvents["subscribe"],
  deps: unknown[],
  debounceMs = 400,
): LiveResource<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [link, setLink] = useState<LinkStatus>("connecting");
  const [nonce, setNonce] = useState(0);
  const refresh = useCallback(() => setNonce((n) => n + 1), []);
  const loader = useRef(load);
  loader.current = load;
  const log = useLog();
  useLinkLog(log, what, link);

  useEffect(() => {
    const ac = new AbortController();
    const started = performance.now();
    loader
      .current(ac.signal)
      .then((d) => {
        log.debug("load.ok", { what, ms: Math.round(performance.now() - started) });
        setData(d);
        setError(null);
      })
      .catch((e: unknown) => {
        if ((e as Error)?.name === "AbortError") return;
        log.warn("load.failed", { what, error: errorMessage(e) });
        setError((e as Error)?.message ?? "Could not load.");
      });
    return () => ac.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nonce, ...deps]);

  useEffect(() => {
    let t: ReturnType<typeof setTimeout> | null = null;
    const off = subscribe(() => {
      if (t) clearTimeout(t);
      t = setTimeout(refresh, debounceMs);
    }, setLink);
    return () => {
      if (t) clearTimeout(t);
      off();
    };
  }, [subscribe, refresh, debounceMs]);

  return { data, error, link, refresh };
}

export type SnapshotState = LiveResource<SreSnapshot>;

export function useSnapshot(range: TimeRange, debounceMs = 400): SnapshotState {
  const { sre } = useAdapters();
  const subscribe = useCallback<ConsoleEvents["subscribe"]>((a, b) => sre.subscribe(a, b), [sre]);
  return useLiveResource(`sre.overview.${range}`, (signal) => sre.snapshot(range, signal), subscribe, [sre, range], debounceMs);
}

export function useSummaries(debounceMs = 400): LiveResource<SummaryForReview[]> {
  const { sre } = useAdapters();
  const subscribe = useCallback<ConsoleEvents["subscribe"]>((a, b) => sre.subscribe(a, b), [sre]);
  return useLiveResource("sre.summaries", (signal) => sre.summaries(signal), subscribe, [sre], debounceMs);
}

/** Incidents MIVA asks to close after a fix held, and those under monitoring (refetched on every incident change). */
export function useCloseReviews(debounceMs = 400): LiveResource<CloseReviewItem[]> {
  const { sre } = useAdapters();
  const subscribe = useCallback<ConsoleEvents["subscribe"]>((a, b) => sre.subscribe(a, b), [sre]);
  return useLiveResource("sre.closeReviews", (signal) => sre.closeReviews(signal), subscribe, [sre], debounceMs);
}

export function useTriage(debounceMs = 300): LiveResource<TriageNotice[]> {
  const { sre } = useAdapters();
  const subscribe = useCallback<ConsoleEvents["subscribe"]>((a, b) => sre.subscribe(a, b), [sre]);
  return useLiveResource("sre.triage", (signal) => sre.triage(signal), subscribe, [sre], debounceMs);
}

/** What the signed-in person did on the console (refetched when a notice changes). */
export function useMyHistory(enabled = true, debounceMs = 300): LiveResource<UserActivity[]> {
  const { sre } = useAdapters();
  const subscribe = useCallback<ConsoleEvents["subscribe"]>(
    (a, b) => (enabled ? sre.subscribe((f) => f.type === "triage" && a(f), b) : () => {}),
    [sre, enabled],
  );
  return useLiveResource("me.history", (signal) => (enabled ? sre.myHistory(signal) : Promise.resolve([])), subscribe, [sre, enabled], debounceMs);
}

export function useOperatorSnapshot(layoutId: string | null): LiveResource<OperatorSnapshot> {
  const { operator } = useAdapters();
  const subscribe = useCallback<ConsoleEvents["subscribe"]>((a, b) => operator.subscribe(a, b), [operator]);
  return useLiveResource("operator.overview", (signal) => operator.snapshot(layoutId, signal), subscribe, [operator, layoutId]);
}

export function useSourceDetail(sourceId: string): LiveResource<SourceDetail> {
  const { operator } = useAdapters();
  const subscribe = useCallback<ConsoleEvents["subscribe"]>((a, b) => operator.subscribe(a, b), [operator]);
  return useLiveResource(`source.detail`, (signal) => operator.sourceDetail(sourceId, signal), subscribe, [operator, sourceId]);
}

export interface SourcesState {
  sources: SourceState[];
  byId: ReadonlyMap<string, SourceState>;
  link: LinkStatus;
  error: string | null;
}

/** All wall sources: initial list, then merged change frames from the feed. */
export function useSources(): SourcesState {
  const { sources: feed } = useAdapters();
  const [byId, setById] = useState<ReadonlyMap<string, SourceState>>(new Map());
  const [order, setOrder] = useState<string[]>([]);
  const [link, setLink] = useState<LinkStatus>("connecting");
  const [error, setError] = useState<string | null>(null);
  const log = useLog();
  useLinkLog(log, "sources", link);

  useEffect(() => {
    const ac = new AbortController();
    const started = performance.now();
    feed
      .list(ac.signal)
      .then((list) => {
        log.info("sources.loaded", {
          count: list.length,
          alarms: list.filter((s) => s.alarms.length).length,
          ms: Math.round(performance.now() - started),
        });
        setOrder(list.map((s) => s.id));
        setById(new Map(list.map((s) => [s.id, s])));
      })
      .catch((e: unknown) => {
        if ((e as Error)?.name === "AbortError") return;
        log.error("sources.failed", { error: errorMessage(e) });
        setError((e as Error)?.message ?? "Could not load the sources.");
      });
    const off = feed.subscribe((changed) => {
      setById((prev) => {
        const next = new Map(prev);
        for (const s of changed) next.set(s.id, s);
        return next;
      });
      setOrder((prev) => {
        const missing = changed.filter((s) => !prev.includes(s.id)).map((s) => s.id);
        return missing.length ? [...prev, ...missing] : prev;
      });
    }, setLink);
    return () => {
      ac.abort();
      off();
    };
  }, [feed, log]);

  const sources = useMemo(() => order.map((id) => byId.get(id)).filter((s): s is SourceState => !!s), [order, byId]);
  return { sources, byId, link, error };
}

/** Layout, loaded from the store and saved on every change. */
export function useLayout(known: ReadonlySet<string>) {
  const { layout: store } = useAdapters();
  const log = useLog();
  const [layout, setLayout] = useState<StoredLayout>(DEFAULT_LAYOUT);
  const loaded = useRef(false);

  useEffect(() => {
    let live = true;
    store.load().then((l) => {
      if (!live) return;
      loaded.current = true;
      setLayout(sanitize(l, known));
    });
    return () => {
      live = false;
    };
  }, [store, known]);

  const update = useCallback(
    (fn: (l: StoredLayout) => StoredLayout) =>
      setLayout((prev) => {
        const next = fn(prev);
        if (loaded.current && next !== prev) {
          log.debug("layout.saved", { widgets: next.widgets.length, custom: next.custom.length });
          store.save(next).catch((e: unknown) => log.warn("layout.save_failed", { error: errorMessage(e) }));
        }
        return next;
      }),
    [store, log],
  );
  return [layout, update] as const;
}

export interface ChatMessageView extends ChatTurn {
  id: number;
  widget?: WidgetSpec;
  error?: boolean;
  streaming?: boolean;
}

const CHAT_KEY = (console: ConsoleKind) => `miva.chat.${console}`;

/** The conversation this browser was in on this console (to reopen it after a reload). A convenience only. */
function storedConversation(console: ConsoleKind): string | null {
  try {
    return localStorage.getItem(CHAT_KEY(console));
  } catch {
    return null;
  }
}

function rememberConversation(console: ConsoleKind, id: string | null): void {
  try {
    if (id) localStorage.setItem(CHAT_KEY(console), id);
    else localStorage.removeItem(CHAT_KEY(console));
  } catch {
    /* storage unavailable: the conversation is still on the backend */
  }
}

/**
 * Chat with the console's MIVA (same tools, ticket form and approval cards as voice), in a stored conversation.
 * Reopens this console's last conversation on load; `close()` has the compaction agent describe it; `open(id)`
 * resumes one from the conversations widget. Logs sizes and ids, never what was said.
 */
export function useConversation(console: ConsoleKind, context?: VoiceContext) {
  const { chat } = useAdapters();
  const log = useLog();
  const [messages, setMessages] = useState<ChatMessageView[]>([]);
  const [busy, setBusy] = useState(false);
  const [info, setInfo] = useState<ConversationInfo | null>(null);
  const [state, setState] = useState<ChatState>("idle");
  const [detail, setDetail] = useState<string | undefined>();
  const seq = useRef(0);
  const waiting = useRef<{ id: number; started: number } | null>(null);
  const ctx = useRef(context);
  ctx.current = context;

  const append = useCallback((m: Omit<ChatMessageView, "id">) => {
    const id = ++seq.current;
    setMessages((ms) => [...ms, { ...m, id }]);
    return id;
  }, []);
  const patch = useCallback((id: number, fn: (m: ChatMessageView) => ChatMessageView) => {
    setMessages((ms) => ms.map((m) => (m.id === id ? fn(m) : m)));
  }, []);
  const where = () => ({ source_id: ctx.current?.source_id ?? undefined, incident_id: ctx.current?.incident_id ?? undefined });

  const ctxKey = JSON.stringify(context ?? null);
  useEffect(() => {
    if (context) chat.setContext(context);
    // keyed on what is on screen, not on every render
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chat, ctxKey]);

  useEffect(() => {
    const a = chat.onConversation((i, turns) => {
      if (i.console !== console) return;
      setInfo(i);
      rememberConversation(console, i.conversation_id);
      if (turns) log.info("chat.opened", { conversation_id: i.conversation_id, turns: turns.length, status: i.status });
      if (turns?.length) {
        // a reopened conversation: show what was said (a new one has nothing yet; keep the message just typed)
        setMessages(
          turns
            .filter((t) => t.role === "user" || t.role === "miva")
            .map((t) => ({ id: ++seq.current, role: t.role as "user" | "miva", text: t.text })),
        );
      }
    });
    const b = chat.onReply((r) => {
      const w = waiting.current;
      waiting.current = null;
      // A drafted widget is model output: only a spec the console can evaluate safely is kept.
      const widget = r.widget && isWidgetSpec(r.widget) ? r.widget : undefined;
      if (r.widget && !widget) log.warn("chat.widget_rejected", where());
      if (w) {
        patch(w.id, (m) => ({ ...m, text: r.text, streaming: false, ...(widget ? { widget } : {}) }));
        log.info("chat.replied", { ...where(), chars: r.text.length, widget: widget?.id ?? null, ms: Math.round(performance.now() - w.started) });
      } else {
        append({ role: "miva", text: r.text, ...(widget ? { widget } : {}) }); // MIVA's own news
        log.info("chat.announced", { chars: r.text.length });
      }
      setBusy(false);
    });
    // MIVA's reply while it is being written: the whole reply so far (streamed); the final reply replaces it.
    const p = chat.onPartial((text) => {
      const w = waiting.current;
      if (w) patch(w.id, (m) => ({ ...m, text, streaming: true }));
    });
    const c = chat.onState((s, d) => {
      setState(s);
      setDetail(d);
      if (s === "offline" && waiting.current) {
        const w = waiting.current;
        waiting.current = null;
        patch(w.id, (m) => ({ ...m, text: "I lost the connection to MIVA. Try again in a moment.", streaming: false, error: true }));
        setBusy(false);
        log.warn("chat.disconnected", { detail: d ?? null });
      }
    });
    void chat.open(console, storedConversation(console)).catch((e) => log.warn("chat.open_failed", { error: errorMessage(e) }));
    return () => {
      a();
      b();
      p();
      c();
      chat.disconnect();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chat, console, log, append, patch]);

  const send = useCallback(
    async (text: string) => {
      const t = text.trim();
      if (!t || busy) return;
      append({ role: "user", text: t });
      const id = append({ role: "miva", text: "", streaming: true });
      waiting.current = { id, started: performance.now() };
      setBusy(true);
      log.info("chat.sent", { ...where(), chars: t.length, history_turns: messages.length });
      try {
        await chat.send(t);
      } catch (e) {
        waiting.current = null;
        log.error("chat.failed", { ...where(), error: errorMessage(e) });
        patch(id, (m) => ({ ...m, text: "I couldn't reach MIVA's chat. Try again in a moment.", streaming: false, error: true }));
        setBusy(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [chat, busy, append, patch, log, messages.length],
  );

  /** Stop waiting for the reply on screen (MIVA may still finish it; it then shows as a new message). */
  const stop = useCallback(() => {
    const w = waiting.current;
    waiting.current = null;
    if (w) patch(w.id, (m) => ({ ...m, text: m.text || "Stopped waiting for this reply.", streaming: false }));
    setBusy(false);
    log.info("chat.stopped");
  }, [patch, log]);

  /** Close the conversation: MIVA finishes, the compaction agent describes it for the conversations widget. */
  const close = useCallback(async () => {
    const cid = info?.conversation_id ?? null;
    log.info("chat.close", { conversation_id: cid });
    const closed = cid ? await chat.close() : null;
    rememberConversation(console, null);
    setInfo(null);
    setMessages([]);
    setBusy(false);
    waiting.current = null;
    await chat.open(console, null);
    return closed;
  }, [chat, console, info, log]);

  /** Continue a conversation from the widget (a closed one reopens when you write in it). */
  const open = useCallback(
    async (conversationId: string) => {
      log.info("chat.resume", { conversation_id: conversationId });
      setMessages([]);
      setBusy(false);
      waiting.current = null;
      rememberConversation(console, conversationId);
      await chat.open(console, conversationId);
    },
    [chat, console, log],
  );

  /** The conversation was deleted on the widget: if it is the one on screen, start fresh. */
  const forget = useCallback(
    (conversationId: string) => {
      if (info?.conversation_id !== conversationId) return;
      rememberConversation(console, null);
      setInfo(null);
      setMessages([]);
      void chat.open(console, null);
    },
    [chat, console, info],
  );

  const addTurn = useCallback((turn: ChatTurn) => append(turn), [append]);
  return { messages, busy, info, state, detail, send, stop, close, open, forget, addTurn };
}

/** The console's conversations for the conversations widget: refreshed on a timer and whenever the chat changes. */
export function useConversationList(console: ConsoleKind, current: ConversationInfo | null, pollMs = 15_000) {
  const { conversations } = useAdapters();
  const log = useLog();
  const [items, setItems] = useState<ConversationInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      setItems(await conversations.list(console));
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
      log.warn("conversations.failed", { error: errorMessage(e) });
    }
  }, [conversations, console, log]);

  useEffect(() => {
    void refresh();
    const t = setInterval(() => void refresh(), pollMs);
    return () => clearInterval(t);
  }, [refresh, pollMs]);
  const key = current ? `${current.conversation_id}:${current.status}:${current.turns}:${current.title}` : "";
  useEffect(() => {
    void refresh();
  }, [key, refresh]);

  const rename = useCallback(
    async (id: string, title: string) => {
      log.info("conversation.rename", { conversation_id: id, chars: title.length });
      await conversations.rename(id, title);
      await refresh();
    },
    [conversations, refresh, log],
  );
  const remove = useCallback(
    async (id: string) => {
      log.info("conversation.delete", { conversation_id: id });
      await conversations.remove(id);
      await refresh();
    },
    [conversations, refresh, log],
  );
  return { items, error, refresh, rename, remove };
}

export function useVoice(onFinalTurn: (t: ChatTurn) => void) {
  const { voice } = useAdapters();
  const log = useLog();
  const [state, setState] = useState<VoiceState>("idle");
  const [detail, setDetail] = useState<string | undefined>();
  const cb = useRef(onFinalTurn);
  cb.current = onFinalTurn;

  useEffect(() => {
    const a = voice.onState((s, d) => {
      if (s === "error") log.error("voice.error", { detail: d ?? null });
      else log.info("voice.state", { state: s });
      setState(s);
      setDetail(d);
    });
    const b = voice.onTranscript((t, final) => {
      if (!final) return;
      log.debug("voice.turn", { role: t.role, chars: t.text.length });
      cb.current(t);
    });
    return () => {
      a();
      b();
      void voice.stop();
    };
  }, [voice, log]);

  const active = state !== "idle" && state !== "error";
  const toggle = useCallback(() => (active ? voice.stop() : voice.start()), [voice, active]);
  return { state, detail, active, toggle };
}

/** Enough of an approval token to correlate lines; never the whole token (it is a short-lived capability). */
export const tokenRef = (token: string): string => (token.length > 6 ? `${token.slice(0, 6)}…` : token);

/**
 * Approve / reject, logged. The body is only `{approved}`: the approver is the signed-in seat on the transport.
 * Rethrows so the card can show the failure.
 */
export function useApprovalDecider(decider: ApprovalDecider) {
  const log = useLog();
  return useCallback(
    async (token: string, approved: boolean) => {
      const started = performance.now();
      const f = { token_ref: tokenRef(token), approved };
      log.info("approval.decide", f);
      try {
        await decider.decide(token, approved);
        log.info("approval.done", { ...f, ms: Math.round(performance.now() - started) });
      } catch (e) {
        log.error("approval.failed", { ...f, error: errorMessage(e) });
        throw e;
      }
    },
    [decider, log],
  );
}

/**
 * The ticket form MIVA fills in (by voice or by chat), and what happened when it was sent. Send / Cancel / edits go
 * back to the channel that showed the form. Logs field names, never values.
 */
export function useTicketForm() {
  const { voice, chat } = useAdapters();
  const log = useLog();
  const [form, setForm] = useState<TicketFormView | null>(null);
  const [outcome, setOutcome] = useState<ReportOutcome | null>(null);
  const from = useRef<ConsoleCards>(voice);

  useEffect(() => {
    const offs = ([voice, chat] as ConsoleCards[]).flatMap((src) => [
      src.onForm((f) => {
        from.current = src;
        setForm(f);
        if (f.status !== "sent") setOutcome(null);
        log.info("ticket.form", { status: f.status, missing: f.missing.length, via: src === voice ? "voice" : "chat" });
      }),
      src.onTicket((o) => {
        setOutcome(o);
        log.info("ticket.result", { ticket_id: o.ticket_id, incident_id: o.incident_id, reused: o.ticket_reused });
      }),
    ]);
    return () => offs.forEach((off) => off());
  }, [voice, chat, log]);

  const confirm = useCallback(
    async (accept: boolean) => {
      log.info(accept ? "ticket.send" : "ticket.cancel");
      await from.current.confirmTicket(accept);
    },
    [log],
  );
  const edit = useCallback(
    async (field: FormField, value: string) => {
      log.info("ticket.edit", { field });
      await from.current.editForm(field, value);
    },
    [log],
  );
  const dismiss = useCallback(() => {
    setForm(null);
    setOutcome(null);
  }, []);
  return { form, outcome, confirm, edit, dismiss };
}

export interface VoiceApprovalCard {
  pending: PendingAction;
  result: VoiceApprovalResult | null;
}

/** Actions MIVA asked for (by voice or by chat) that wait for a person's approval on this console (human in the
 * loop). The decision goes back to the channel that showed the card. Logs tool names and decisions, never the
 * readback text. */
export function useVoiceApprovals(keepResultMs = 8000) {
  const { voice, chat } = useAdapters();
  const log = useLog();
  const [cards, setCards] = useState<VoiceApprovalCard[]>([]);
  const owner = useRef(new Map<string, ConsoleCards>());

  useEffect(() => {
    const offs = ([voice, chat] as ConsoleCards[]).flatMap((src) => [
      src.onApproval((pending) => {
        owner.current.set(pending.token, src);
        log.info("approval.shown", { tool: pending.request.tool, tier: pending.risk_tier ?? null, via: src === voice ? "voice" : "chat" });
        setCards((cs) => [...cs.filter((c) => c.pending.token !== pending.token), { pending, result: null }]);
      }),
      src.onApprovalResult((result) => {
        log.info("approval.result", { tool: result.tool, status: result.status });
        setCards((cs) => cs.map((c) => (c.pending.token === result.token ? { ...c, result } : c)));
        setTimeout(() => {
          setCards((cs) => cs.filter((c) => c.pending.token !== result.token));
          owner.current.delete(result.token);
        }, keepResultMs);
      }),
    ]);
    return () => offs.forEach((off) => off());
  }, [voice, chat, log, keepResultMs]);

  const decide = useCallback(
    async (token: string, approved: boolean) => {
      const tool = cards.find((c) => c.pending.token === token)?.pending.request.tool ?? null;
      log.info(approved ? "approval.approve" : "approval.reject", { tool });
      await (owner.current.get(token) ?? voice).decideApproval(token, approved);
    },
    [voice, log, cards],
  );
  return { cards, decide };
}

/** MIVA's live activity, plus Approve / Reject for the executor's actions waiting in it. */
export interface MivaActivity {
  items: ActivityItem[]; // oldest first, capped
  link: LinkStatus;
  decide: (token: string, approved: boolean) => Promise<void>;
  /** Every step kept for one incident, oldest first (its "earlier steps"). */
  history: (incidentId: string) => Promise<ActivityItem[]>;
}

export function useMivaActivity(cap = 300): MivaActivity {
  const { activity } = useAdapters();
  const log = useLog();
  const [items, setItems] = useState<ActivityItem[]>([]);
  const [link, setLink] = useState<LinkStatus>("connecting");
  useEffect(() => {
    setItems([]);
    return activity.subscribe(
      (item) => setItems((xs) => (xs.some((x) => x.id === item.id) ? xs : [...xs, item].slice(-cap))),
      setLink,
    );
  }, [activity, cap]);
  useLinkLog(log, "activity", link);
  const decide = useCallback(
    async (token: string, approved: boolean) => {
      const f = { token_ref: tokenRef(token), approved, via: "activity" };
      log.info("approval.decide", f);
      try {
        await activity.decide(token, approved);
        log.info("approval.done", f);
      } catch (e) {
        log.error("approval.failed", { ...f, error: errorMessage(e) });
        throw e;
      }
    },
    [activity, log],
  );
  const history = useCallback((incidentId: string) => activity.history(incidentId), [activity]);
  return { items, link, decide, history };
}

/** The paired phone's events (temporary widget): newest first, each event once, with the lanes it came on. */
export interface PhoneEvents {
  items: PhoneEventItem[]; // newest first, capped
  stats: PhoneListenerStats | null;
  link: LinkStatus;
}

/** Fold one frame into the feed (pure: the hook and its tests share it). */
export function applyPhoneFrame(state: Omit<PhoneEvents, "link">, f: PhoneEventFrame, cap = 200): Omit<PhoneEvents, "link"> {
  let items = state.items;
  if (f.type === "event" && f.item && !items.some((i) => i.event.id === f.item!.event.id)) {
    items = [f.item, ...items].slice(0, cap);
  } else if (f.type === "lane" && f.event_id && f.via) {
    const via = f.via;
    items = items.map((i) => (i.event.id === f.event_id && !i.lanes.includes(via) ? { ...i, lanes: [...i.lanes, via] } : i));
  }
  return { items, stats: f.stats ?? state.stats };
}

export function usePhoneEvents(cap = 200): PhoneEvents {
  const { phoneEvents } = useAdapters();
  const log = useLog();
  const [feed, setFeed] = useState<Omit<PhoneEvents, "link">>({ items: [], stats: null });
  const [link, setLink] = useState<LinkStatus>("connecting");
  useEffect(() => {
    setFeed({ items: [], stats: null });
    return phoneEvents.subscribe((f) => setFeed((s) => applyPhoneFrame(s, f, cap)), setLink);
  }, [phoneEvents, cap]);
  useLinkLog(log, "phone_events", link);
  return { ...feed, link };
}

// ------------------------------------------------------------------ phone calls (MIVA's caller agent)
export interface PhoneCalls {
  /** Newest call first. */
  calls: PhoneCallView[];
  /** Each call's transcript, oldest turn first. */
  lines: Record<string, PhoneTranscriptLine[]>;
  link: LinkStatus;
  /** The owner's answer when a caller asks for them. Resolves to miva-wss's detail ("" when it worked). */
  reply: (sessionId: string, decision: "take" | "busy") => Promise<string>;
}

type CallFeed = Pick<PhoneCalls, "calls" | "lines">;

/** Fold one frame in: a call's view replaces the old one (new calls go first); a turn replaces the same turn. */
export function applyCallFrame(s: CallFeed, f: PhoneCallFrame, keep = 10): CallFeed {
  if (f.type === "call" && f.call) {
    const c = f.call;
    const rest = s.calls.filter((x) => x.session_id !== c.session_id);
    const known = rest.length !== s.calls.length;
    const calls = known ? s.calls.map((x) => (x.session_id === c.session_id ? c : x)) : [c, ...rest].slice(0, keep);
    return { ...s, calls };
  }
  if (f.type === "line" && f.line) {
    const l = f.line;
    const had = s.lines[l.session_id] ?? [];
    const next = had.some((x) => x.turn === l.turn) ? had.map((x) => (x.turn === l.turn ? l : x)) : [...had, l].sort((a, b) => a.turn - b.turn);
    return { ...s, lines: { ...s.lines, [l.session_id]: next } };
  }
  return s;
}

export function usePhoneCalls(keep = 10): PhoneCalls {
  const { phoneCalls } = useAdapters();
  const log = useLog();
  const [feed, setFeed] = useState<CallFeed>({ calls: [], lines: {} });
  const [link, setLink] = useState<LinkStatus>("connecting");
  useEffect(() => {
    setFeed({ calls: [], lines: {} });
    return phoneCalls.subscribe((f) => setFeed((s) => applyCallFrame(s, f, keep)), setLink);
  }, [phoneCalls, keep]);
  useLinkLog(log, "phone_calls", link);
  const reply = useCallback(
    async (sessionId: string, decision: "take" | "busy") => {
      try {
        const r = await phoneCalls.reply(sessionId, decision);
        log.info("phone.owner_reply", { session_id: sessionId, decision, ok: r.ok });
        return r.ok ? "" : r.detail || "MIVA could not pass that on";
      } catch (e) {
        log.warn("phone.owner_reply_failed", { session_id: sessionId, error: errorMessage(e) });
        return errorMessage(e);
      }
    },
    [phoneCalls, log],
  );
  return { ...feed, link, reply };
}

// ------------------------------------------------------------------ phone controls (Bluetooth + auto-answer)
export type PhoneControlPending = "connect" | "disconnect" | "auto_answer" | null;

export interface PhoneControlsState {
  /** The latest state; null until the first answer. */
  controls: PhoneControls | null;
  /** The backend itself could not be reached ("" when fine). */
  error: string;
  /** The control in flight (its buttons are disabled meanwhile). */
  pending: PhoneControlPending;
  bluetooth: (action: "connect" | "disconnect") => Promise<void>;
  setAutoAnswer: (enabled: boolean) => Promise<void>;
}

/** Polls GET /phone/controls every `pollMs`; a control's answer replaces the state at once. */
/** A check of the switch that failed (auto_answer null, with its error) keeps the last confirmed switch: shown as
 *  unconfirmed, never as "off". The error stays, so the widget can say so and lock the switch. */
export function keepKnownAutoAnswer(prev: PhoneControls | null, next: PhoneControls): PhoneControls {
  if (next.auto_answer === null && next.auto_answer_error && prev?.auto_answer)
    return { ...next, auto_answer: prev.auto_answer };
  return next;
}

export function usePhoneControls(pollMs = 5000): PhoneControlsState {
  const { phoneControls } = useAdapters();
  const log = useLog();
  const [controls, setControls] = useState<PhoneControls | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState<PhoneControlPending>(null);
  const busy = useRef(false); // a poll that lands mid-control would show the state from before it

  useEffect(() => {
    let alive = true;
    let ctrl: AbortController | null = null;
    const poll = async () => {
      if (busy.current) return;
      ctrl = new AbortController();
      try {
        const c = await phoneControls.state(ctrl.signal);
        if (alive && !busy.current) {
          setControls((prev) => keepKnownAutoAnswer(prev, c));
          setError("");
        }
      } catch (e) {
        if (alive && !ctrl.signal.aborted) setError(errorMessage(e));
      }
    };
    void poll();
    const id = setInterval(() => void poll(), pollMs);
    return () => {
      alive = false;
      ctrl?.abort();
      clearInterval(id);
    };
  }, [phoneControls, pollMs]);

  const run = useCallback(
    async (what: Exclude<PhoneControlPending, null>, act: () => Promise<PhoneControls>, fields: Record<string, unknown>) => {
      busy.current = true;
      setPending(what);
      try {
        const c = await act();
        setControls((prev) => keepKnownAutoAnswer(prev, c));
        setError("");
        log.info("phone.control", { control: what, ...fields, detail: c.detail });
      } catch (e) {
        setError(errorMessage(e));
        log.warn("phone.control_failed", { control: what, ...fields, error: errorMessage(e) });
      } finally {
        busy.current = false;
        setPending(null);
      }
    },
    [log],
  );
  const bluetooth = useCallback(
    (action: "connect" | "disconnect") => run(action, () => phoneControls.bluetooth(action), { action }),
    [run, phoneControls],
  );
  const setAutoAnswer = useCallback(
    (enabled: boolean) => run("auto_answer", () => phoneControls.autoAnswer(enabled), { enabled }),
    [run, phoneControls],
  );
  return { controls, error, pending, bluetooth, setAutoAnswer };
}
