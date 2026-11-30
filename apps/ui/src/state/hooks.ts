import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  ChatContext,
  ChatTurn,
  FormField,
  OperatorSnapshot,
  PendingAction,
  ReportOutcome,
  SummaryForReview,
  SourceDetail,
  SourceState,
  SreSnapshot,
  TicketFormView,
  TimeRange,
  VoiceApprovalResult,
  WidgetSpec,
} from "../contracts";
import type { ApprovalDecider, ConsoleEvents, LinkStatus, MivaChat, StoredLayout, VoiceState } from "../adapters/ports";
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

/** Chat with MIVA: keeps the transcript, streams replies, picks up drafted widgets. */
export function useChat(chat: MivaChat, context?: ChatContext) {
  const ctx = useRef(context);
  ctx.current = context;
  const [messages, setMessages] = useState<ChatMessageView[]>([]);
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);
  const abort = useRef<AbortController | null>(null);
  const history = useRef<ChatTurn[]>([]);
  const log = useLog();

  const append = useCallback((m: Omit<ChatMessageView, "id">) => {
    const id = ++seq.current;
    setMessages((ms) => [...ms, { ...m, id }]);
    return id;
  }, []);

  const patch = useCallback((id: number, fn: (m: ChatMessageView) => ChatMessageView) => {
    setMessages((ms) => ms.map((m) => (m.id === id ? fn(m) : m)));
  }, []);

  const send = useCallback(
    async (text: string) => {
      const t = text.trim();
      if (!t || busy) return;
      setBusy(true);
      const prior = history.current;
      append({ role: "user", text: t });
      const id = append({ role: "miva", text: "", streaming: true });
      const ac = new AbortController();
      abort.current = ac;
      let reply = "";
      // Never log what was said: lengths and ids only (chat is untrusted and may be personal).
      const where = { source_id: ctx.current?.source_id, incident_id: ctx.current?.incident_id };
      const started = performance.now();
      let widget: string | null = null;
      let failed = false;
      log.info("chat.sent", { ...where, chars: t.length, history_turns: prior.length });
      try {
        for await (const ev of chat.send(prior, t, ac.signal, ctx.current)) {
          if (ev.type === "text") {
            reply += ev.delta;
            patch(id, (m) => ({ ...m, text: reply }));
          } else if (ev.type === "widget") {
            if (isWidgetSpec(ev.spec)) {
              widget = ev.spec.id;
              patch(id, (m) => ({ ...m, widget: ev.spec }));
            } else log.warn("chat.widget_rejected", where);
          } else if (ev.type === "error") {
            failed = true;
            log.warn("chat.error", { ...where, error: ev.message });
            patch(id, (m) => ({ ...m, text: reply || ev.message, error: true }));
          }
        }
        if (!failed) log.info("chat.replied", { ...where, chars: reply.length, widget, ms: Math.round(performance.now() - started) });
      } catch (e) {
        if ((e as Error)?.name === "AbortError") log.info("chat.stopped", { ...where, chars: reply.length });
        else {
          log.error("chat.failed", { ...where, error: errorMessage(e) });
          patch(id, (m) => ({ ...m, text: "I couldn't reach the backend. Try again in a moment.", error: true }));
        }
      } finally {
        patch(id, (m) => ({ ...m, streaming: false }));
        const turns: ChatTurn[] = [{ role: "user", text: t }, { role: "miva", text: reply }];
        history.current = [...prior, ...turns].slice(-20);
        abort.current = null;
        setBusy(false);
      }
    },
    [chat, busy, append, patch, log],
  );

  const stop = useCallback(() => abort.current?.abort(), []);
  const addTurn = useCallback((turn: ChatTurn) => append(turn), [append]);
  const clear = useCallback(() => {
    setMessages([]);
    history.current = [];
  }, []);

  return { messages, busy, send, stop, clear, addTurn };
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

/** The ticket form MIVA fills in over voice, and what happened when it was sent. Logs field names, never values. */
export function useTicketForm() {
  const { voice } = useAdapters();
  const log = useLog();
  const [form, setForm] = useState<TicketFormView | null>(null);
  const [outcome, setOutcome] = useState<ReportOutcome | null>(null);

  useEffect(() => {
    const a = voice.onForm((f) => {
      setForm(f);
      if (f.status !== "sent") setOutcome(null);
      log.info("ticket.form", { status: f.status, missing: f.missing.length });
    });
    const b = voice.onTicket((o) => {
      setOutcome(o);
      log.info("ticket.result", { ticket_id: o.ticket_id, incident_id: o.incident_id, reused: o.ticket_reused });
    });
    return () => {
      a();
      b();
    };
  }, [voice, log]);

  const confirm = useCallback(
    async (accept: boolean) => {
      log.info(accept ? "ticket.send" : "ticket.cancel");
      await voice.confirmTicket(accept);
    },
    [voice, log],
  );
  const edit = useCallback(
    async (field: FormField, value: string) => {
      log.info("ticket.edit", { field });
      await voice.editForm(field, value);
    },
    [voice, log],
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

/** Actions MIVA asked for over voice that wait for a person's approval on this console (human in the loop).
 * Logs tool names and decisions, never the readback text. */
export function useVoiceApprovals(keepResultMs = 8000) {
  const { voice } = useAdapters();
  const log = useLog();
  const [cards, setCards] = useState<VoiceApprovalCard[]>([]);

  useEffect(() => {
    const a = voice.onApproval((pending) => {
      log.info("approval.shown", { tool: pending.request.tool, tier: pending.risk_tier ?? null });
      setCards((cs) => [...cs.filter((c) => c.pending.token !== pending.token), { pending, result: null }]);
    });
    const b = voice.onApprovalResult((result) => {
      log.info("approval.result", { tool: result.tool, status: result.status });
      setCards((cs) => cs.map((c) => (c.pending.token === result.token ? { ...c, result } : c)));
      setTimeout(() => setCards((cs) => cs.filter((c) => c.pending.token !== result.token)), keepResultMs);
    });
    return () => {
      a();
      b();
    };
  }, [voice, log, keepResultMs]);

  const decide = useCallback(
    async (token: string, approved: boolean) => {
      const tool = cards.find((c) => c.pending.token === token)?.pending.request.tool ?? null;
      log.info(approved ? "approval.approve" : "approval.reject", { tool });
      await voice.decideApproval(token, approved);
    },
    [voice, log, cards],
  );
  return { cards, decide };
}
