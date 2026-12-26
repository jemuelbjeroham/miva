import { describe, expect, it, vi } from "vitest";
import { readConfig, resolveUrl, toWs } from "../config";
import type { ChatEvent, ConsoleFrame } from "../contracts";
import { createAdapters } from ".";
import { HttpConversations, HttpError, HttpOperatorData, HttpSourceFeed, HttpSreData, parseSse } from "./live/httpAdapters";
import { WsChat } from "./live/wsChat";
import { MockChatLink } from "./mock/mockChat";
import { LocalLayoutStore } from "./localLayout";
import { MockChat, MockSreData } from "./mock/mockAdapters";
import { MockOperatorData, MockSourceFeed } from "./mock/mockOperator";
import { DEFAULT_LAYOUT } from "../sre/layout";

const NOW = Date.parse("2026-11-29T22:04:00Z");

describe("config + composition root", () => {
  it("defaults to live data and the local service ports", () => {
    const c = readConfig({});
    expect(c).toMatchObject({ dataSource: "live", backendUrl: "http://localhost:8000", voiceUrl: "http://localhost:8010" });
    expect(readConfig({ VITE_DATA_SOURCE: "live", VITE_BACKEND_URL: "https://b.example/" }).backendUrl).toBe("https://b.example");
    expect(toWs("https://b.example")).toBe("wss://b.example");
  });

  it("a path is on the page's own origin (cloud: one load balancer in front of everything)", () => {
    expect(resolveUrl("/api", "https://miva.example")).toBe("https://miva.example/api");
    expect(resolveUrl("/", "https://miva.example")).toBe("https://miva.example");
    expect(resolveUrl("http://localhost:8000/", "https://miva.example")).toBe("http://localhost:8000");
    expect(toWs(resolveUrl("/", "https://miva.example"))).toBe("wss://miva.example");
  });

  it("the operator wall is live on sample data too (the SRE console stays on samples)", () => {
    const a = createAdapters(readConfig({ VITE_DATA_SOURCE: "mock" }));
    expect(a.sources).toBeInstanceOf(HttpSourceFeed);
    expect(a.operator).toBeInstanceOf(HttpOperatorData);
    expect(a.sre).toBeInstanceOf(MockSreData);
    const sample = createAdapters(readConfig({ VITE_DATA_SOURCE: "mock", VITE_OPERATOR_SOURCE: "mock" }));
    expect(sample.sources).toBeInstanceOf(MockSourceFeed);
    expect(sample.operator).toBeInstanceOf(MockOperatorData);
  });

  it("picks live adapters by default, sample data only when asked", () => {
    expect(createAdapters(readConfig({ VITE_DATA_SOURCE: "mock" })).mode).toBe("mock");
    const live = createAdapters(readConfig({}));
    expect(live.mode).toBe("live");
    expect(live.sre).toBeInstanceOf(HttpSreData);
    expect(live.chat).toBeInstanceOf(WsChat);
    expect(live.conversations).toBeInstanceOf(HttpConversations);
    // chat reaches the real MIVA with voice, also on sample data; sample chat only when voice is sample too
    expect(createAdapters(readConfig({ VITE_DATA_SOURCE: "mock" })).chat).toBeInstanceOf(WsChat);
    expect(createAdapters(readConfig({ VITE_DATA_SOURCE: "mock", VITE_VOICE_SOURCE: "mock" })).chat).toBeInstanceOf(MockChatLink);
  });
});

describe("MockSreData", () => {
  it("derives KPIs and hourly buckets from the incidents", async () => {
    const src = new MockSreData(() => NOW, 0, 0);
    const s = await src.snapshot("24h");
    expect(s.kpis).toMatchObject({ open_incidents: 7, sev1_active: 1, live_bridges: 2, pending_approvals: 2 });
    expect(s.opened_per_hour).toHaveLength(24);
    expect(s.opened_per_hour.reduce((n, b) => n + b.opened, 0)).toBe(17);
    expect((await src.snapshot("7d")).opened_per_hour).toHaveLength(7);
  });

  it("decides an approval once, logs it and notifies subscribers", async () => {
    const src = new MockSreData(() => NOW, 0, 0);
    const events: ConsoleFrame[] = [];
    const off = src.subscribe((e) => events.push(e));
    await src.decide("PA-91f2", true);
    const s = await src.snapshot("24h");
    expect(s.approvals.map((a) => a.token)).toEqual(["PA-77ac"]);
    expect(s.activity[0]).toMatchObject({ agent: "Executor", outcome: "ok", tool: "switch_encoder" });
    expect(events).toHaveLength(1);
    await expect(src.decide("PA-91f2", true)).rejects.toThrow(/expired|already/);
    off();
  });
});

describe("MockChat", () => {
  it("streams text then a widget for a widget request", async () => {
    const out: ChatEvent[] = [];
    for await (const e of new MockChat(0).send([], "add a widget: SEV2s by channel this week")) out.push(e);
    expect(out.at(-1)).toEqual({ type: "done" });
    expect(out.find((e) => e.type === "widget")).toBeTruthy();
    expect(out.filter((e) => e.type === "text").map((e) => (e as { delta: string }).delta).join("")).toMatch(/draft widget/);
  });
});

describe("HttpSreData", () => {
  const ok = (body: unknown, status = 200) => new Response(body === undefined ? null : JSON.stringify(body), { status });

  it("GETs the overview with cookies and the range", async () => {
    const fetcher = vi.fn().mockResolvedValue(ok({ range: "7d" }));
    const src = new HttpSreData("http://api", fetcher);
    await src.snapshot("7d");
    expect(fetcher).toHaveBeenCalledWith("http://api/sre/overview?range=7d", expect.objectContaining({ credentials: "include" }));
  });

  it("POSTs only the decision: the approver comes from the session, not the body", async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    await new HttpSreData("http://api", fetcher).decide("PA 1", false);
    const [url, init] = fetcher.mock.calls[0];
    expect(url).toBe("http://api/sre/executor/approvals/PA%201");
    expect(init).toMatchObject({ method: "POST", credentials: "include" });
    expect(JSON.parse(init.body)).toEqual({ approved: false });
  });

  it("lists summaries to review and POSTs only the approved summary", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(ok([])).mockResolvedValueOnce(ok({ status: "approved" }));
    const src = new HttpSreData("http://api", fetcher);
    expect(await src.summaries()).toEqual([]);
    const summary = { headline: "h", what_happened: "w", impact: "", root_cause: null, resolution: null, what_worked: [], follow_ups: [] };
    await src.approveSummary("INC 9", summary);
    expect(fetcher.mock.calls.map((c) => c[0])).toEqual(["http://api/sre/summaries", "http://api/sre/summaries/INC%209"]);
    const init = fetcher.mock.calls[1][1];
    expect(init).toMatchObject({ method: "POST", credentials: "include" });
    expect(JSON.parse(init.body)).toEqual({ summary });
  });

  it("surfaces the backend's error detail", async () => {
    const fetcher = vi.fn().mockResolvedValue(ok({ detail: "approval expired" }, 409));
    const err = await new HttpSreData("http://api", fetcher).decide("t", true).catch((e) => e);
    expect(err).toBeInstanceOf(HttpError);
    expect(err).toMatchObject({ status: 409, message: "approval expired" });
  });

  it("subscribes to WS /events, reports status, reconnects after a drop", async () => {
    vi.useFakeTimers();
    const sockets: FakeSocket[] = [];
    const src = new HttpSreData("https://api", vi.fn(), (url) => {
      const s = new FakeSocket(url);
      sockets.push(s);
      return s as unknown as WebSocket;
    });
    const events: ConsoleFrame[] = [];
    const statuses: string[] = [];
    const off = src.subscribe((e) => events.push(e), (s) => statuses.push(s));
    expect(sockets[0].url).toBe("wss://api/events");
    sockets[0].onopen?.();
    sockets[0].onmessage?.({ data: JSON.stringify({ type: "incident", incident_id: "INC-1", ts: "x" }) });
    sockets[0].onmessage?.({ data: "not json" });
    expect(events).toHaveLength(1);
    sockets[0].onclose?.();
    expect(statuses).toEqual(["connecting", "live", "offline"]);
    vi.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(2);
    off();
    expect(sockets[1].closed).toBe(true);
    vi.useRealTimers();
  });
});

describe("parseSse", () => {
  it("handles events split across chunks", async () => {
    const enc = new TextEncoder();
    const parts = ['data: {"type":"text","delta":"Hel', 'lo"}\n\ndata: {"type":"done"}\n', "\n"];
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        parts.forEach((p) => c.enqueue(enc.encode(p)));
        c.close();
      },
    });
    const out: ChatEvent[] = [];
    for await (const e of parseSse(body)) out.push(e);
    expect(out).toEqual([{ type: "text", delta: "Hello" }, { type: "done" }]);
  });
});

describe("LocalLayoutStore", () => {
  it("round-trips and ignores corrupt data", async () => {
    const mem = new Map<string, string>();
    const storage = { getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => void mem.set(k, v) };
    const store = new LocalLayoutStore("k", storage);
    expect(await store.load()).toBeNull();
    await store.save(DEFAULT_LAYOUT);
    expect(await store.load()).toEqual(DEFAULT_LAYOUT);
    mem.set("k", "{nope");
    expect(await store.load()).toBeNull();
  });
});

class FakeSocket {
  onopen?: () => void;
  onmessage?: (m: { data: unknown }) => void;
  onclose?: () => void;
  closed = false;
  constructor(readonly url: string) {}
  close() {
    this.closed = true;
  }
}
