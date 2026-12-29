import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { WsActivity } from "../../adapters/live/wsActivity";
import { MockActivity } from "../../adapters/mock/mockActivity";
import type { ActivityItem, IncidentRow, PendingApproval } from "../../contracts";
import { groupActivity, LiveActivity } from "./liveActivity";

const NOW = Date.parse("2026-12-01T10:00:00Z");
let n = 0;
const item = (over: Partial<ActivityItem>): ActivityItem => ({
  id: `A-${++n}`,
  ts: new Date(NOW - 60_000 + n * 1000).toISOString(),
  incident_id: "INC-1",
  agent: "executor_agent",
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
    const { rerender } = render(<LiveActivity items={[...items]} link="live" decide={decide} history={feed.history.bind(feed)} now={NOW} />);
    const inc = screen.getByRole("region", { name: "INC-2041" });
    expect(within(inc).getByText("Waiting for you")).toBeTruthy();
    expect(within(inc).getByText(/Run restart_pod \(channel=CH-04, system=playout\)\?/)).toBeTruthy();
    await userEvent.click(within(inc).getByRole("button", { name: "Approve" }));
    expect(decide).toHaveBeenCalledWith("SAMPLE-restart-ch04", true);
    rerender(<LiveActivity items={[...items]} link="live" decide={decide} history={feed.history.bind(feed)} now={NOW} />);
    const after = screen.getByRole("region", { name: "INC-2041" });
    expect(within(after).queryByRole("button", { name: "Approve" })).toBeNull();
    expect(within(after).getByText("Plan run")).toBeTruthy();
    expect(screen.getByRole("region", { name: "INC-2038" })).toBeTruthy();
  });

  it("says when nothing has happened and when the stream is down", () => {
    render(<LiveActivity items={[]} link="offline" decide={vi.fn()} history={vi.fn()} now={NOW} />);
    expect(screen.getByText(/hasn't done anything yet/)).toBeTruthy();
    expect(screen.getByText("Offline: reconnecting")).toBeTruthy();
  });

  it("renders tool output as text, never markup", () => {
    const evil = item({ detail: '<img src=x onerror="alert(1)">', tool: "check_pod_status" });
    const { container } = render(<LiveActivity items={[evil]} link="live" decide={vi.fn()} history={vi.fn()} now={NOW} />);
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(/onerror/)).toBeTruthy();
  });

  it("shows a refused decision", async () => {
    const decide = vi.fn().mockRejectedValue(new Error("no executor action is waiting on that approval"));
    const waiting = item({ outcome: "pending_approval", approval: card, step: 3 });
    render(<LiveActivity items={[waiting]} link="live" decide={decide} history={vi.fn()} now={NOW} />);
    await act(() => userEvent.click(screen.getByRole("button", { name: "Reject" })));
    expect(screen.getByRole("alert").textContent).toContain("no executor action is waiting");
  });
});

describe("LiveActivity: active incidents and earlier steps", () => {
  const row = (id: string, status: IncidentRow["status"]) => ({ id, status }) as unknown as IncidentRow;

  it("drops a closed incident once its learning loop is done and keeps a just-opened one the snapshot doesn't list yet", () => {
    const items = [
      item({ incident_id: "INC-open", agent: "troubleshooting_agent", summary: "created the plan: 6 steps from RB-PLAYOUT-002 (confidence high)" }),
      item({ incident_id: "INC-done", agent: "miva_system", summary: "incident closed by sre", ts: new Date(NOW - 11 * 60_000).toISOString() }),
      item({ incident_id: "INC-learning", agent: "learning_loop", summary: "new issue: extracted channel CH-01 side A, system encoder", outcome: "info" }),
      item({ incident_id: "INC-new", agent: "miva_system", summary: "opened the incident on CH-11 (channel_off_air)" }),
      item({ incident_id: "INC-old", agent: "miva_system", summary: "old", ts: new Date(NOW - 3 * 3600_000).toISOString() }),
    ];
    const incidents = [row("INC-open", "escalated"), row("INC-done", "closed"), row("INC-learning", "closed")];
    render(<LiveActivity items={items} link="live" decide={vi.fn()} history={vi.fn()} now={NOW} incidents={incidents} />);
    expect(screen.getByRole("region", { name: "INC-open" })).toBeTruthy();
    expect(screen.getByRole("region", { name: "INC-learning" })).toBeTruthy(); // closed, but learning right now
    expect(screen.getByRole("region", { name: "INC-new" })).toBeTruthy();
    expect(screen.queryByRole("region", { name: "INC-done" })).toBeNull();
    expect(screen.queryByRole("region", { name: "INC-old" })).toBeNull();
    expect(within(screen.getByRole("region", { name: "INC-open" })).getByText("troubleshooting_agent")).toBeTruthy();
    expect(screen.getByText(/3 active incidents/)).toBeTruthy();
  });

  it("drops a closed incident shortly after its learning loop finished, so incidents do not pile up", () => {
    const at = (ms: number) => new Date(NOW - ms).toISOString();
    const items = [
      item({ incident_id: "INC-learned", agent: "learning_loop", summary: "learned: 2 chunks embedded", outcome: "ok", ts: at(20_000) }),
      item({ incident_id: "INC-linked", agent: "learning_loop", summary: "graph updated: INC-1 now AFFECTS CH-07", outcome: "ok", ts: at(5_000) }),
      item({ incident_id: "INC-learning", agent: "learning_loop", summary: "learning from the closed incident", outcome: "running", ts: at(60_000) }),
      item({ incident_id: "INC-unlearned", agent: "miva_system", summary: "incident closed by sre", ts: at(4 * 60_000) }),
    ];
    const incidents = ["INC-learned", "INC-linked", "INC-learning", "INC-unlearned"].map((id) => row(id, "closed"));
    render(<LiveActivity items={items} link="live" decide={vi.fn()} history={vi.fn()} now={NOW} incidents={incidents} />);
    expect(screen.queryByRole("region", { name: "INC-learned" })).toBeNull(); // learned 20 s ago: gone
    expect(screen.getByRole("region", { name: "INC-linked" })).toBeTruthy(); // its last line is still on screen
    expect(screen.getByRole("region", { name: "INC-learning" })).toBeTruthy(); // the loop is still running
    expect(screen.queryByRole("region", { name: "INC-unlearned" })).toBeNull(); // closed, nothing to learn, 4 min ago
  });

  it("opens every step of the incident on 'earlier steps', then folds back", async () => {
    const live = Array.from({ length: 7 }, (_, i) => item({ incident_id: "INC-9", agent: "executor_agent", summary: `step ${i + 1}: done` }));
    const older = [item({ incident_id: "INC-9", agent: "voice_agent", summary: "meeting started: MIVA joined the bridge, listening", ts: new Date(NOW - 50 * 60_000).toISOString() })];
    const history = vi.fn().mockResolvedValue([...older, ...live]);
    render(<LiveActivity items={live} link="live" decide={vi.fn()} history={history} now={NOW} perIncident={5} />);
    const inc = screen.getByRole("region", { name: "INC-9" });
    expect(within(inc).getAllByRole("listitem")).toHaveLength(5);
    await act(() => userEvent.click(within(inc).getByRole("button", { name: "2 earlier steps" })));
    expect(history).toHaveBeenCalledWith("INC-9");
    expect(within(inc).getAllByRole("listitem")).toHaveLength(8); // all 7 live + the older one, each once
    expect(within(inc).getByText(/MIVA joined the bridge, listening/)).toBeTruthy();
    await userEvent.click(within(inc).getByRole("button", { name: "Show fewer steps" }));
    expect(within(inc).getAllByRole("listitem")).toHaveLength(5);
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
