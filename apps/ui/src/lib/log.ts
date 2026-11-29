/**
 * Structured logging for the consoles. Every line is a `UiLogRecord` with the same correlation keys the services
 * log (session_id, trace_id, incident_id), so one incident can be followed from a click to the tool call.
 *
 * Rules: log events, ids, counts and timings. Never log chat text, transcripts, alarm notes or secrets:
 * those are untrusted and may be personal. Logging must never throw or slow the page.
 */
import type { LogLevel, LogValue, UiLogBatch, UiLogRecord } from "../contracts";

export type LogFields = Record<string, LogValue | undefined>;

export interface LogSink {
  write(record: UiLogRecord): void;
  flush?(): void;
}

const RANK: Record<LogLevel, number> = { debug: 10, info: 20, warn: 30, error: 40 };
const PROMOTED = ["console", "trace_id", "incident_id", "source_id"] as const;
const MAX_STR = 300;
const MAX_FIELDS = 40;

export function parseLevel(v: string | undefined, fallback: LogLevel = "info"): LogLevel {
  return v && v in RANK ? (v as LogLevel) : fallback;
}

function hex(bytes: number): string {
  const a = new Uint8Array(bytes);
  crypto.getRandomValues(a);
  return Array.from(a, (b) => b.toString(16).padStart(2, "0")).join("");
}

/** 32-hex trace id (W3C trace-context). */
export const newTraceId = (): string => hex(16);
/** `traceparent` header value for a new span in `traceId`. */
export const traceparent = (traceId: string): string => `00-${traceId}-${hex(8)}-01`;

export function errorMessage(e: unknown): string {
  return e instanceof Error ? e.message : typeof e === "string" ? e : "unknown error";
}

function clean(v: LogValue | undefined): LogValue | undefined {
  if (typeof v === "string") return v.length > MAX_STR ? `${v.slice(0, MAX_STR)}…` : v;
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  return v;
}

export class Logger {
  constructor(
    private readonly sinks: LogSink[],
    readonly sessionId: string,
    private readonly minLevel: LogLevel = "info",
    private readonly bound: LogFields = {},
    private readonly clock: () => number = Date.now,
  ) {}

  /** A logger whose lines all carry `fields` (e.g. `{console: "operator"}`). */
  child(fields: LogFields): Logger {
    return new Logger(this.sinks, this.sessionId, this.minLevel, { ...this.bound, ...fields }, this.clock);
  }

  enabled(level: LogLevel): boolean {
    return RANK[level] >= RANK[this.minLevel];
  }

  debug(event: string, fields?: LogFields) {
    this.log("debug", event, fields);
  }
  info(event: string, fields?: LogFields) {
    this.log("info", event, fields);
  }
  warn(event: string, fields?: LogFields) {
    this.log("warn", event, fields);
  }
  error(event: string, fields?: LogFields) {
    this.log("error", event, fields);
  }

  flush() {
    for (const s of this.sinks) s.flush?.();
  }

  log(level: LogLevel, event: string, fields: LogFields = {}) {
    if (!this.enabled(level)) return;
    const all: LogFields = { ...this.bound, ...fields };
    const rest: Record<string, LogValue> = {};
    let n = 0;
    for (const [k, v] of Object.entries(all)) {
      if (v === undefined || (PROMOTED as readonly string[]).includes(k) || n >= MAX_FIELDS) continue;
      rest[k] = clean(v) as LogValue;
      n++;
    }
    const pick = (k: (typeof PROMOTED)[number]) => (typeof all[k] === "string" ? (all[k] as string) : null);
    const record: UiLogRecord = {
      ts: new Date(this.clock()).toISOString(),
      level,
      service: "ui",
      event,
      session_id: this.sessionId,
      console: (pick("console") as UiLogRecord["console"]) ?? null,
      trace_id: pick("trace_id"),
      incident_id: pick("incident_id"),
      source_id: pick("source_id"),
      fields: rest,
    };
    for (const s of this.sinks) {
      try {
        s.write(record);
      } catch {
        /* a broken sink must never break the page */
      }
    }
  }
}

/** Browser devtools. One line per record, the record object attached for filtering. */
export class ConsoleSink implements LogSink {
  constructor(private readonly out: Pick<Console, "debug" | "info" | "warn" | "error"> = console) {}
  write(r: UiLogRecord) {
    const where = [r.console, r.incident_id, r.source_id].filter(Boolean).join(" ");
    this.out[r.level](`[miva] ${r.event}${where ? ` (${where})` : ""}`, r);
  }
}

/** Keeps records in memory (tests, and a "copy logs" button later). */
export class MemorySink implements LogSink {
  records: UiLogRecord[] = [];
  write(r: UiLogRecord) {
    this.records.push(r);
  }
  events(): string[] {
    return this.records.map((r) => r.event);
  }
}

type Fetch = typeof fetch;

/**
 * Ships records to the backend (`POST /ui/logs`, a `UiLogBatch`) so they land in the same log pipeline as the
 * services. Buffers, flushes every `intervalMs` or at `batchSize`, and on page hide (keepalive). Drops the oldest
 * lines past `maxBuffer` and reports how many. Never retries in a loop and never logs its own failures to itself.
 */
export class HttpLogSink implements LogSink {
  private buf: UiLogRecord[] = [];
  private dropped = 0;
  private timer: ReturnType<typeof setInterval> | null = null;

  constructor(
    private readonly url: string,
    private readonly fetcher: Fetch = (...a) => fetch(...a),
    private readonly batchSize = 25,
    private readonly maxBuffer = 200,
    intervalMs = 5000,
  ) {
    if (intervalMs > 0) this.timer = setInterval(() => this.flush(), intervalMs);
    if (typeof window !== "undefined") {
      window.addEventListener("pagehide", () => this.flush());
      document.addEventListener("visibilitychange", () => document.visibilityState === "hidden" && this.flush());
    }
  }

  write(r: UiLogRecord) {
    this.buf.push(r);
    if (this.buf.length > this.maxBuffer) {
      this.dropped += this.buf.length - this.maxBuffer;
      this.buf = this.buf.slice(-this.maxBuffer);
    }
    if (this.buf.length >= this.batchSize) this.flush();
  }

  flush() {
    while (this.buf.length) {
      const batch: UiLogBatch = { records: this.buf.splice(0, this.maxBuffer), dropped: this.dropped };
      this.dropped = 0;
      void this.fetcher(this.url, {
        method: "POST",
        credentials: "include",
        keepalive: true,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(batch),
      }).catch(() => {
        /* backend unreachable: these lines are lost; the console sink still has them */
      });
    }
  }

  close() {
    if (this.timer) clearInterval(this.timer);
    this.flush();
  }
}

/** A logger that writes nowhere (default for adapters constructed without one). */
export const nullLogger = new Logger([], "none", "error");
