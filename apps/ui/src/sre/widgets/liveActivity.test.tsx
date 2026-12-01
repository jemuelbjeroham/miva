import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { WsActivity } from "../../adapters/live/wsActivity";
import { MockActivity } from "../../adapters/mock/mockActivity";
import type { ActivityItem, PendingApproval } from "../../contracts";
import { groupActivity, LiveActivity } from "./liveActivity";

const NOW = Date.parse("2026-12-01T10:00:00Z");
let n = 0;
const item = (over: Partial<ActivityItem>): ActivityItem => ({
  id: `A-${++n}`,
  ts: new Date(NOW - 60_000 + n * 1000).toISOString(),
  incident_id: "INC-1",
  agent: "Executor",
  summary: "step 1: check_pod_status done",
  tool: null,
  outcome: "ok",
  detail: null,
  ...over,
});
const card: PendingApproval = {
  token: "tok-1",
  request: { incident_id: "INC-1", tool: "restart_pod", args: { channel: "CH-04", system: "playout" }, requested_by: "executor" },
  readback: "Run restart_pod (channel=CH-04, system=playout)?",
  approver_roles: ["playout_sre", "shift_lead"],
  risk_tier: "medium",
  expires_at: new Date(NOW + 90_000).toISOString(),
};

describe("groupActivity", () => {
  it("groups per incident, newest first, with anything waiting for a person on top", () => {
    const waiting = item({ incident_id: "INC-1", summary: "step 3: waiting", outcome: "pending_approval", approval: card, step: 3 });
    const items = [item({ incident_id: "INC-1" }), waiting, item({ incident_id: "INC-2", summary: "started", outcome: "running" })];
    const groups = groupActivity(items);
    expect(groups.map((g) => g.incident_id)).toEqual(["INC-1", "INC-2"]);
    expect(groups[0].state).toBe("waiting");
    expect(groups[0].waiting.map((w) => w.id)).toEqual([waiting.id]);
    expect(groups[1].state).toBe("working");
    const settled = groupActivity([...items, item({ incident_id: "INC-1", outcome: "ok", resolves: waiting.id })]);
    expect(settled.find((g) => g.incident_id === "INC-1")!.waiting).toEqual([]);
  });

  it("reads a finished or stopped run from the executor's last word", () => {
    const done = groupActivity([item({ summary: "running the plan: 2 steps", outcome: "running" }), item({ summary: "plan run finished", outcome: "ok" })]);
    expect(done[0].state).toBe("done");
    const stopped = groupActivity([item({ summary: "stopped: step 1 (restart_pod) was rejected", outcome: "denied" })]);
    expect(stopped[0].state).toBe("stopped");
  });
});

describe("LiveActivity", () => {
  it("shows the executor's action and sends Approve, then the card is settled", async () => {
    const feed = new MockActivity(() => NOW, 0);
    const items: ActivityItem[] = [];
    feed.subscribe((i) => items.push(i));
    const decide = vi.fn((t: string, a: boolean) => feed.decide(t, a));
    const { rerender } = render(<LiveActivity items={[...items]} link="live" decide={decide} now={NOW} />);
    const inc = screen.getByRole("region", { name: "INC-2041" });
    expect(within(inc).getByText("Waiting for you")).toBeTruthy();
    expect(within(inc).getByText(/Run restart_pod \(channel=CH-04, system=playout\)\?/)).toBeTruthy();
    await userEvent.click(within(inc).getByRole("button", { name: "Approve" }));
    expect(decide).toHaveBeenCalledWith("SAMPLE-restart-ch04", true);
    rerender(<LiveActivity items={[...items]} link="live" decide={decide} now={NOW} />);
    const after = screen.getByRole("region", { name: "INC-2041" });
    expect(within(after).queryByRole("button", { name: "Approve" })).toBeNull();
    expect(within(after).getByText("Plan run")).toBeTruthy();
    expect(screen.getByRole("region", { name: "INC-2038" })).toBeTruthy();
  });

  it("says when nothing has happened and when the stream is down", () => {
    render(<LiveActivity items={[]} link="offline" decide={vi.fn()} now={NOW} />);
    expect(screen.getByText(/hasn't done anything yet/)).toBeTruthy();
    expect(screen.getByText("Offline: reconnecting")).toBeTruthy();
  });

  it("renders tool output as text, never markup", () => {
    const evil = item({ detail: '<img src=x onerror="alert(1)">', tool: "check_pod_status" });
    const { container } = render(<LiveActivity items={[evil]} link="live" decide={vi.fn()} now={NOW} />);
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(/onerror/)).toBeTruthy();
  });

  it("shows a refused decision", async () => {
    const decide = vi.fn().mockRejectedValue(new Error("no executor action is waiting on that approval"));
    const waiting = item({ outcome: "pending_approval", approval: card, step: 3 });
    render(<LiveActivity items={[waiting]} link="live" decide={decide} now={NOW} />);
    await act(() => userEvent.click(screen.getByRole("button", { name: "Reject" })));
    expect(screen.getByRole("alert").textContent).toContain("no executor action is waiting");
  });
});

describe("WsActivity", () => {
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

  it("streams items from WS /activity/stream and posts decisions to the executor route", async () => {
    const sockets: FakeSocket[] = [];
    const fetcher = vi.fn().mockResolvedValue(new Response("{}", { status: 200, headers: { "content-type": "application/json" } }));
    const src = new WsActivity("https://api", fetcher, (url) => {
      const s = new FakeSocket(url);
      sockets.push(s);
      return s as unknown as WebSocket;
    });
    const got: ActivityItem[] = [];
    const off = src.subscribe((i) => got.push(i));
    expect(sockets[0].url).toBe("wss://api/activity/stream");
    sockets[0].onmessage?.({ data: JSON.stringify(item({})) });
    sockets[0].onmessage?.({ data: JSON.stringify({ type: "alert" }) });
    expect(got).toHaveLength(1);
    await src.decide("tok 1", false);
    const [url, init] = fetcher.mock.calls[0];
    expect(url).toBe("https://api/sre/executor/approvals/tok%201");
    expect(JSON.parse(String(init.body))).toEqual({ approved: false });
    off();
    expect(sockets[0].closed).toBe(true);
  });
});
