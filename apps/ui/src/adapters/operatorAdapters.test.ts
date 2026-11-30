import { describe, expect, it, vi } from "vitest";
import type { SourceState } from "../contracts";
import { HttpConversations, HttpOperatorData, HttpSourceFeed } from "./live/httpAdapters";
import { MockOperatorChat, MockOperatorData, MockSourceFeed } from "./mock/mockOperator";

const NOW = Date.parse("2026-11-29T22:04:00Z");
const clock = () => NOW;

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

describe("MockSourceFeed", () => {
  it("lists 28 sources and streams meter changes while subscribed", () => {
    vi.useFakeTimers();
    const feed = new MockSourceFeed(clock, 400);
    const frames: SourceState[][] = [];
    const statuses: string[] = [];
    const off = feed.subscribe((c) => frames.push(c), (s) => statuses.push(s));
    vi.advanceTimersByTime(800);
    expect(statuses).toEqual(["live"]);
    expect(frames).toHaveLength(2);
    expect(frames[0].some((s) => s.id === "LINK-1")).toBe(false); // black feed: no audio to move
    off();
    vi.advanceTimersByTime(800);
    expect(frames).toHaveLength(2);
    vi.useRealTimers();
  });
});

describe("MockOperatorData", () => {
  it("snapshot has the seat, the layout and the CH-04 approval", async () => {
    const op = new MockOperatorData(new MockSourceFeed(clock, 0), clock, 0);
    const s = await op.snapshot(null);
    expect(s.seat).toMatchObject({ desk: "Desk 3", role: "playout_lead" });
    expect(s.layout.id).toBe("evening-4x4");
    expect((await op.snapshot("sports-3x3")).layout.columns).toBe(3);
    expect(s.approvals.map((a) => a.readback)).toEqual(["Switch CH-04 to the backup encoder"]);
  });

  it("approving the switch moves CH-04 to B on the feed and records it", async () => {
    const feed = new MockSourceFeed(clock, 0);
    const op = new MockOperatorData(feed, clock, 0);
    const changed: string[] = [];
    feed.subscribe((c) => changed.push(...c.map((s) => `${s.id}:${s.on_air}`)));
    const events: string[] = [];
    op.subscribe((e) => events.push(e.type));
    await op.decide("PA-91f2", true);
    expect(changed).toEqual(["CH-04-A:false", "CH-04-B:true"]);
    expect(events).toEqual(["approval"]);
    expect((await op.snapshot(null)).approvals).toEqual([]);
    expect((await op.sourceDetail("CH-04-B")).timeline.at(-1)?.event).toMatch(/Approved/);
    await expect(op.decide("PA-91f2", true)).rejects.toThrow();
  });

  it("source detail pairs A with B and carries lip-sync history", async () => {
    const op = new MockOperatorData(new MockSourceFeed(clock, 0), clock, 0);
    const d = await op.sourceDetail("CH-04-A");
    expect(d).toMatchObject({ source_id: "CH-04-A", pair_id: "CH-04-B", incident_id: "INC-2041" });
    expect(d.history.map((h) => h.source_id)).toEqual(["CH-04-A", "CH-04-B"]);
    expect(d.history[0].points.at(-1)![1]).toBeGreaterThan(150);
    expect(d.history[1].points.at(-1)![1]).toBeLessThan(10);
    await expect(op.sourceDetail("NOPE")).rejects.toThrow(/Unknown source/);
    expect((await op.sourceDetail("LINK-1")).history).toEqual([]);
  });
});

describe("MockOperatorChat", () => {
  const text = async (chat: MockOperatorChat, q: string, source_id?: string) => {
    let out = "";
    for await (const e of chat.send([], q, undefined, { console: "operator", source_id })) if (e.type === "text") out += e.delta;
    return out;
  };
  const chat = new MockOperatorChat(new MockSourceFeed(clock, 0), 0);

  it("answers about the selected source", async () => {
    expect(await text(chat, "What's wrong?", "CH-04-A")).toMatch(/CH-04 Sports A, audio is out of sync.*\+180 ms/);
    expect(await text(chat, "Is it clean?", "CH-01-A")).toMatch(/CH-01 News A is clean/);
  });

  it("points switch requests at the approval, never claims to act", async () => {
    expect(await text(chat, "Switch it to B", "CH-04-A")).toMatch(/needs a playout lead's approval/);
  });

  it("summarises the wall when nothing is selected", async () => {
    expect(await text(chat, "What needs attention?")).toMatch(/^4 sources have alarms/);
  });
});

describe("HTTP operator adapters", () => {
  const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });

  it("calls the operator routes with cookies", async () => {
    const fetcher = vi.fn().mockImplementation(() => Promise.resolve(json({})));
    const op = new HttpOperatorData("http://api", fetcher);
    await op.snapshot("sports 3x3");
    await op.snapshot(null);
    await op.sourceDetail("CH-04/A");
    fetcher.mockResolvedValueOnce(new Response(null, { status: 204 }));
    await op.decide("PA-1", true);
    expect(fetcher.mock.calls.map((c) => c[0])).toEqual([
      "http://api/operator/overview?layout=sports%203x3",
      "http://api/operator/overview",
      "http://api/operator/sources/CH-04%2FA",
      "http://api/operator/approvals/PA-1",
    ]);
    expect(fetcher.mock.calls.every((c) => c[1].credentials === "include")).toBe(true);
    expect(JSON.parse(fetcher.mock.calls[3][1].body)).toEqual({ approved: true });
  });

  it("source feed: list over HTTP, changes over WS /operator/sources/stream", async () => {
    const fetcher = vi.fn().mockResolvedValue(json([{ id: "CH-01-A" }]));
    const sockets: FakeSocket[] = [];
    const feed = new HttpSourceFeed("https://api", fetcher, (url) => {
      const s = new FakeSocket(url);
      sockets.push(s);
      return s as unknown as WebSocket;
    });
    expect(await feed.list()).toEqual([{ id: "CH-01-A" }]);
    const got: string[][] = [];
    const off = feed.subscribe((c) => got.push(c.map((s) => s.id)));
    expect(sockets[0].url).toBe("wss://api/operator/sources/stream");
    sockets[0].onmessage?.({ data: JSON.stringify({ type: "sources", sources: [{ id: "CH-04-A" }] }) });
    sockets[0].onmessage?.({ data: JSON.stringify({ type: "other" }) });
    expect(got).toEqual([["CH-04-A"]]);
    off();
    expect(sockets[0].closed).toBe(true);
  });

  it("conversations list, rename and delete on the backend", async () => {
    const info = { conversation_id: "CONV-0123456789ab", title: "x" };
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify([info]), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ...info, title: "CH-04" }), { status: 200 }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    const store = new HttpConversations("http://api", fetcher);
    expect(await store.list("operator")).toEqual([info]);
    expect((await store.rename("CONV-0123456789ab", "CH-04")).title).toBe("CH-04");
    await store.remove("CONV-0123456789ab");
    const calls = fetcher.mock.calls.map(([url, init]) => [init.method ?? "GET", url, init.body ?? null]);
    expect(calls).toEqual([
      ["GET", "http://api/conversations?console=operator&limit=50", null],
      ["PATCH", "http://api/conversations/CONV-0123456789ab", JSON.stringify({ title: "CH-04" })],
      ["DELETE", "http://api/conversations/CONV-0123456789ab", null],
    ]);
  });
});

describe("HTTP logging and tracing", () => {
  it("sends a traceparent per request and logs failures with the same trace id", async () => {
    const { Logger, MemorySink } = await import("../lib/log");
    const sink = new MemorySink();
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "down" }), { status: 503 }));
    const op = new HttpOperatorData("http://api", fetcher, undefined, new Logger([sink], "s1", "debug"));
    await expect(op.snapshot(null)).rejects.toThrow("down");
    const tp: string = fetcher.mock.calls[0][1].headers.traceparent;
    const traceId = tp.split("-")[1];
    expect(sink.records).toHaveLength(1);
    expect(sink.records[0]).toMatchObject({ event: "http.failed", level: "warn", trace_id: traceId });
    expect(sink.records[0].fields).toMatchObject({ method: "GET", route: "/operator/overview", status: 503 });
  });
});
