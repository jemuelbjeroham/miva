import { describe, expect, it, vi } from "vitest";
import { ConsoleSink, HttpLogSink, Logger, MemorySink, newTraceId, parseLevel, traceparent } from "./log";

const NOW = Date.parse("2026-11-29T22:04:00Z");

describe("Logger", () => {
  it("writes UiLogRecords with ids promoted and the rest in fields", () => {
    const sink = new MemorySink();
    const log = new Logger([sink], "s1", "debug", { console: "operator" }, () => NOW);
    log.child({ incident_id: "INC-1" }).info("chat.sent", { source_id: "CH-04-A", chars: 12, skipped: undefined });
    expect(sink.records).toEqual([
      {
        ts: "2026-11-29T22:04:00.000Z",
        level: "info",
        service: "ui",
        event: "chat.sent",
        session_id: "s1",
        console: "operator",
        trace_id: null,
        incident_id: "INC-1",
        source_id: "CH-04-A",
        fields: { chars: 12 },
      },
    ]);
  });

  it("drops lines below its level, truncates long strings, survives a broken sink", () => {
    const sink = new MemorySink();
    const broken = { write: () => { throw new Error("boom"); } };
    const log = new Logger([broken, sink], "s1", "info");
    log.debug("noise");
    log.warn("long", { error: "x".repeat(1000), n: Number.NaN });
    expect(sink.events()).toEqual(["long"]);
    expect(String(sink.records[0].fields.error).length).toBe(301);
    expect(sink.records[0].fields.n).toBeNull();
  });

  it("parses levels and makes W3C trace ids", () => {
    expect([parseLevel("warn"), parseLevel("loud"), parseLevel(undefined, "debug")]).toEqual(["warn", "info", "debug"]);
    const t = newTraceId();
    expect(t).toMatch(/^[0-9a-f]{32}$/);
    expect(traceparent(t)).toMatch(new RegExp(`^00-${t}-[0-9a-f]{16}-01$`));
  });

  it("console sink uses the record's level", () => {
    const out = { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() };
    new Logger([new ConsoleSink(out)], "s1", "debug", { console: "sre" }).error("ui.crash", { incident_id: "INC-9" });
    expect(out.error).toHaveBeenCalledWith("[miva] ui.crash (sre INC-9)", expect.objectContaining({ event: "ui.crash" }));
  });
});

describe("HttpLogSink", () => {
  it("batches to POST /ui/logs, flushes at batch size, reports drops", async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(null, { status: 202 }));
    const sink = new HttpLogSink("http://api/ui/logs", fetcher, 3, 4, 0);
    const log = new Logger([sink], "s1", "debug");
    log.info("a");
    log.info("b");
    expect(fetcher).not.toHaveBeenCalled();
    log.info("c");
    expect(fetcher).toHaveBeenCalledTimes(1);
    const [url, init] = fetcher.mock.calls[0];
    expect(url).toBe("http://api/ui/logs");
    expect(init).toMatchObject({ method: "POST", credentials: "include", keepalive: true });
    expect(JSON.parse(init.body).records.map((r: { event: string }) => r.event)).toEqual(["a", "b", "c"]);
  });

  it("keeps only the newest lines when the buffer is full, and never throws when the backend is down", async () => {
    const fetcher = vi.fn().mockRejectedValue(new Error("offline"));
    const sink = new HttpLogSink("http://api/ui/logs", fetcher, 100, 2, 0);
    const log = new Logger([sink], "s1", "debug");
    ["a", "b", "c", "d"].forEach((e) => log.info(e));
    sink.flush();
    const body = JSON.parse(fetcher.mock.calls[0][1].body);
    expect(body).toMatchObject({ dropped: 2 });
    expect(body.records.map((r: { event: string }) => r.event)).toEqual(["c", "d"]);
    await Promise.resolve();
  });
});
