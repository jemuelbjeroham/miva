/**
 * Live adapters for the backend (REST + WebSockets). Route list: apps/ui/README.md.
 * All requests send cookies (`credentials: "include"`): identity comes from the session, never from the body.
 */
import type {
  ChatEvent,
  ConsoleFrame,
  ConsoleKind,
  ConversationInfo,
  OperatorSnapshot,
  SourceDetail,
  SourceState,
  SourceStreamFrame,
  SreSnapshot,
  IncidentSummary,
  CloseAction,
  CloseDecision,
  CloseOutcome,
  CloseReviewItem,
  SummaryDecision,
  SummaryForReview,
  DismissAllResult,
  TriageAction,
  UserActivity,
  TriageDecision,
  TriageNotice,
  TimeRange,
} from "../../contracts";
import { toWs } from "../../config";
import { errorMessage, newTraceId, nullLogger, traceparent, type Logger } from "../../lib/log";
import type {
  ConversationStore,
  LinkStatus,
  OperatorDataSource,
  SourceFeed,
  SreDataSource,
  Unsubscribe,
} from "../ports";
import { csrfToken, signalSignedOut } from "../../lib/session";

export class HttpError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

type Fetch = typeof fetch;
export type SocketFactory = (url: string) => WebSocket;
const defaultFetch: Fetch = (...a) => fetch(...a);
const defaultSocket: SocketFactory = (url) => new WebSocket(url);

async function check(r: Response): Promise<Response> {
  if (r.ok) return r;
  let detail = r.statusText;
  try {
    const body = await r.json();
    detail = typeof body?.detail === "string" ? body.detail : detail;
  } catch {
    /* not JSON */
  }
  throw new HttpError(r.status, detail || `HTTP ${r.status}`);
}

/**
 * Small JSON-over-HTTP client bound to one base URL. Each request is its own trace: it sends a W3C `traceparent`
 * header and logs `http.ok` (debug) or `http.failed` (warn) with the same `trace_id`, so a console line can be
 * matched to the backend's lines for that request.
 */
export class Http {
  constructor(
    readonly baseUrl: string,
    private readonly fetcher: Fetch = defaultFetch,
    private readonly log: Logger = nullLogger,
  ) {}

  async get<T>(path: string, signal?: AbortSignal): Promise<T> {
    const r = await this.send("GET", path, { credentials: "include", signal });
    return (await r.json()) as T;
  }

  /** PATCH / DELETE (and anything else) with an optional JSON body. */
  async request(method: string, path: string, body?: unknown): Promise<Response> {
    return this.send(method, path, {
      method,
      credentials: "include",
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  }

  async post(path: string, body: unknown, init: RequestInit = {}): Promise<Response> {
    return this.send("POST", path, {
      method: "POST",
      credentials: "include",
      ...init,
      headers: { "Content-Type": "application/json", ...(init.headers ?? {}) },
      body: JSON.stringify(body),
    });
  }

  private async send(method: string, path: string, init: RequestInit): Promise<Response> {
    const trace_id = newTraceId();
    const route = path.split("?")[0];
    const started = performance.now();
    const headers: Record<string, string> = { ...(init.headers as Record<string, string> | undefined), traceparent: traceparent(trace_id) };
    const token = csrfToken();
    if (token && method !== "GET") headers["X-CSRF-Token"] = token;
    try {
      const r = await check(await this.fetcher(`${this.baseUrl}${path}`, { ...init, headers }));
      this.log.debug("http.ok", { trace_id, method, route, status: r.status, ms: Math.round(performance.now() - started) });
      return r;
    } catch (e) {
      if ((e as Error)?.name === "AbortError") throw e;
      if (e instanceof HttpError && e.status === 401 && !route.startsWith("/auth/")) signalSignedOut();
      this.log.warn("http.failed", {
        trace_id,
        method,
        route,
        status: e instanceof HttpError ? e.status : null,
        error: errorMessage(e),
        ms: Math.round(performance.now() - started),
      });
      throw e;
    }
  }
}

/** A WebSocket that reconnects (1 s doubling to 15 s) and hands each parsed JSON frame to `onFrame`. */
export function reconnectingSocket(
  url: string,
  onFrame: (data: unknown) => void,
  onStatus?: (s: LinkStatus) => void,
  socketFactory: SocketFactory = defaultSocket,
  log: Logger = nullLogger,
): Unsubscribe {
  const route = url.replace(/^wss?:\/\/[^/]+/, "");
  let ws: WebSocket | null = null;
  let closed = false;
  let backoff = 1000;
  let timer: ReturnType<typeof setTimeout> | null = null;

  const open = () => {
    if (closed) return;
    onStatus?.("connecting");
    ws = socketFactory(url);
    ws.onopen = () => {
      if (backoff > 1000) log.info("ws.reconnected", { route });
      backoff = 1000;
      onStatus?.("live");
    };
    ws.onmessage = (m) => {
      try {
        onFrame(JSON.parse(String(m.data)));
      } catch {
        /* ignore malformed frames */
      }
    };
    ws.onclose = () => {
      if (closed) return;
      onStatus?.("offline");
      log.warn("ws.closed", { route, retry_ms: backoff });
      timer = setTimeout(open, backoff);
      backoff = Math.min(backoff * 2, 15_000);
    };
  };
  open();
  return () => {
    closed = true;
    if (timer) clearTimeout(timer);
    ws?.close();
  };
}

function subscribeEvents(baseUrl: string, socketFactory: SocketFactory, log: Logger) {
  return (onEvent: (e: ConsoleFrame) => void, onStatus?: (s: LinkStatus) => void): Unsubscribe =>
    reconnectingSocket(
      `${toWs(baseUrl)}/events`,
      (d) => {
        const e = d as ConsoleFrame;
        if (e && typeof e.type === "string") onEvent(e);
      },
      onStatus,
      socketFactory,
      log,
    );
}

// ------------------------------------------------------------------ SRE console
export class HttpSreData implements SreDataSource {
  private readonly http: Http;
  readonly subscribe: SreDataSource["subscribe"];

  constructor(baseUrl: string, fetcher: Fetch = defaultFetch, socketFactory: SocketFactory = defaultSocket, log: Logger = nullLogger) {
    this.http = new Http(baseUrl, fetcher, log);
    this.subscribe = subscribeEvents(baseUrl, socketFactory, log);
  }

  snapshot(range: TimeRange, signal?: AbortSignal): Promise<SreSnapshot> {
    return this.http.get(`/sre/overview?range=${encodeURIComponent(range)}`, signal);
  }

  /** The snapshot's approvals are the executor's waiting actions: decided where the executor waits on them. */
  async decide(token: string, approved: boolean): Promise<void> {
    await this.http.post(`/sre/executor/approvals/${encodeURIComponent(token)}`, { approved });
  }

  async acknowledgeAlert(incidentId: string): Promise<void> {
    await this.http.post(`/sre/alerts/${encodeURIComponent(incidentId)}/ack`, {});
  }

  triage(signal?: AbortSignal): Promise<TriageNotice[]> {
    return this.http.get("/sre/triage?limit=50", signal);
  }

  async decideTriage(noticeId: string, action: TriageAction): Promise<TriageNotice> {
    const body: TriageDecision = { action };
    const r = await this.http.post(`/sre/triage/${encodeURIComponent(noticeId)}`, body);
    return (await r.json()) as TriageNotice;
  }

  async dismissAllTriage(): Promise<DismissAllResult> {
    const r = await this.http.post("/sre/triage/dismiss-all", {});
    return (await r.json()) as DismissAllResult;
  }

  async revertTriage(noticeId: string): Promise<TriageNotice> {
    const r = await this.http.post(`/sre/triage/${encodeURIComponent(noticeId)}/revert`, {});
    return (await r.json()) as TriageNotice;
  }

  myHistory(signal?: AbortSignal): Promise<UserActivity[]> {
    return this.http.get("/me/history?limit=100", signal);
  }

  summaries(signal?: AbortSignal): Promise<SummaryForReview[]> {
    return this.http.get("/sre/summaries", signal);
  }

  async approveSummary(incidentId: string, summary: IncidentSummary): Promise<void> {
    const body: SummaryDecision = { summary };
    await this.http.post(`/sre/summaries/${encodeURIComponent(incidentId)}`, body);
  }

  closeReviews(signal?: AbortSignal): Promise<CloseReviewItem[]> {
    return this.http.get("/sre/close-reviews", signal);
  }

  async decideClose(incidentId: string, action: CloseAction, details: IncidentSummary): Promise<CloseOutcome> {
    const body: CloseDecision = { action, details };
    const r = await this.http.post(`/sre/close-reviews/${encodeURIComponent(incidentId)}`, body);
    return (await r.json()) as CloseOutcome;
  }
}

// ------------------------------------------------------------------ operator console
export class HttpOperatorData implements OperatorDataSource {
  private readonly http: Http;
  readonly subscribe: OperatorDataSource["subscribe"];

  constructor(baseUrl: string, fetcher: Fetch = defaultFetch, socketFactory: SocketFactory = defaultSocket, log: Logger = nullLogger) {
    this.http = new Http(baseUrl, fetcher, log);
    this.subscribe = subscribeEvents(baseUrl, socketFactory, log);
  }

  snapshot(layoutId: string | null, signal?: AbortSignal): Promise<OperatorSnapshot> {
    const q = layoutId ? `?layout=${encodeURIComponent(layoutId)}` : "";
    return this.http.get(`/operator/overview${q}`, signal);
  }

  sourceDetail(sourceId: string, signal?: AbortSignal): Promise<SourceDetail> {
    return this.http.get(`/operator/sources/${encodeURIComponent(sourceId)}`, signal);
  }

  async decide(token: string, approved: boolean): Promise<void> {
    await this.http.post(`/operator/approvals/${encodeURIComponent(token)}`, { approved });
  }
}

/** GET /operator/sources once, then WS /operator/sources/stream with changed sources. */
export class HttpSourceFeed implements SourceFeed {
  private readonly http: Http;

  constructor(
    private readonly baseUrl: string,
    fetcher: Fetch = defaultFetch,
    private readonly socketFactory: SocketFactory = defaultSocket,
    private readonly log: Logger = nullLogger,
  ) {
    this.http = new Http(baseUrl, fetcher, log);
  }

  list(signal?: AbortSignal): Promise<SourceState[]> {
    return this.http.get("/operator/sources", signal);
  }

  subscribe(onChange: (changed: SourceState[]) => void, onStatus?: (s: LinkStatus) => void): Unsubscribe {
    return reconnectingSocket(
      `${toWs(this.baseUrl)}/operator/sources/stream`,
      (d) => {
        const f = d as SourceStreamFrame;
        if (f?.type === "sources" && Array.isArray(f.sources)) onChange(f.sources);
      },
      onStatus,
      this.socketFactory,
      this.log,
    );
  }
}

// ------------------------------------------------------------------ chat
/** Split an SSE byte stream into ChatEvents (`data: {...}` lines, blank line between events). */
export async function* parseSse(body: ReadableStream<Uint8Array>): AsyncIterable<ChatEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    buf += decoder.decode(value ?? new Uint8Array(), { stream: !done });
    let cut: number;
    while ((cut = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, cut);
      buf = buf.slice(cut + 2);
      const data = block
        .split("\n")
        .filter((l) => l.startsWith("data:"))
        .map((l) => l.slice(5).trimStart())
        .join("\n");
      if (!data) continue;
      try {
        yield JSON.parse(data) as ChatEvent;
      } catch {
        yield { type: "error", message: "MIVA sent a reply the console could not read." };
      }
    }
    if (done) return;
  }
}

/** POST {path} {history, text, context} -> text/event-stream. `/sre/chat` or `/operator/chat`. */
/** The console's conversations (backend /conversations): list, rename, delete. Chat itself runs on WS /chat. */
export class HttpConversations implements ConversationStore {
  private readonly http: Http;

  constructor(baseUrl: string, fetcher: Fetch = defaultFetch, log: Logger = nullLogger) {
    this.http = new Http(baseUrl, fetcher, log);
  }

  list(console: ConsoleKind, signal?: AbortSignal): Promise<ConversationInfo[]> {
    return this.http.get<ConversationInfo[]>(`/conversations?console=${console}&limit=50`, signal);
  }

  async rename(conversationId: string, title: string): Promise<ConversationInfo> {
    const r = await this.http.request("PATCH", `/conversations/${encodeURIComponent(conversationId)}`, { title });
    return (await r.json()) as ConversationInfo;
  }

  async remove(conversationId: string): Promise<void> {
    await this.http.request("DELETE", `/conversations/${encodeURIComponent(conversationId)}`);
  }
}
