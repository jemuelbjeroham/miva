import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ChatContext } from "../contracts";
import type { MivaChat } from "../adapters/ports";
import { MockChatLink } from "../adapters/mock/mockChat";
import { AdaptersProvider } from "../state/adapters";
import { testAdapters } from "../testing/mockAdapters";
import { OperatorPage } from "./OperatorPage";
import { SourcePage } from "./SourcePage";

beforeEach(() => {
  Object.defineProperty(HTMLElement.prototype, "scrollTo", { value: () => {}, configurable: true });
});

function renderWith(ui: React.ReactElement, adapters = testAdapters()) {
  render(<AdaptersProvider adapters={adapters}>{ui}</AdaptersProvider>);
  return adapters;
}

const wall = () => screen.findByRole("region", { name: "Multiview wall" });

describe("OperatorPage", () => {
  it("shows every multiviewer source and the wall from its layout", async () => {
    renderWith(<OperatorPage />);
    expect(await screen.findByRole("heading", { level: 1, name: "CH-04 Sports A is out of lip-sync; MIVA is on it" })).toBeTruthy();
    const w = await wall();
    await waitFor(() => expect(within(w).getAllByRole("button")).toHaveLength(13));
    expect(within(w).getByRole("button", { name: /CH-04 Sports A, on air, alarm: LIP-SYNC \+180 ms/ })).toBeTruthy();
    const list = screen.getByRole("complementary", { name: "Sources" });
    expect(within(list).getByRole("button", { name: "All 28" })).toBeTruthy();
    expect(within(list).getByRole("button", { name: "Alarms 4" })).toBeTruthy();
  });

  it("filters the source list", async () => {
    renderWith(<OperatorPage />);
    const list = await screen.findByRole("complementary", { name: "Sources" });
    await waitFor(() => within(list).getByRole("button", { name: "Alarms 4" }));
    await userEvent.click(within(list).getByRole("button", { name: "Alarms 4" }));
    const rows = within(list).getAllByRole("button").filter((b) => b.className.includes("src"));
    expect(rows).toHaveLength(4);
    await userEvent.type(within(list).getByLabelText("Filter sources"), "kids");
    expect(within(list).getAllByRole("button").filter((b) => b.className.includes("src"))).toHaveLength(1);
  });

  it("switches to alarms-only view and to another layout", async () => {
    renderWith(<OperatorPage />);
    const w = await wall();
    await waitFor(() => expect(within(w).getAllByRole("button")).toHaveLength(13));
    await userEvent.click(screen.getByRole("button", { name: "Alarms only" }));
    expect(within(w).getAllByRole("button")).toHaveLength(4);
    await userEvent.click(screen.getByRole("button", { name: "Wall" }));
    await userEvent.selectOptions(screen.getByLabelText("Wall layout"), "sports-3x3");
    await waitFor(() => expect(within(w).getAllByRole("button")).toHaveLength(6));
  });

  it("selecting a tile scopes the chat and voice to that source", async () => {
    const seen: (ChatContext | undefined)[] = [];
    const chat: MivaChat = {
      async *send(_h, _t, _s, context) {
        seen.push(context);
        yield { type: "text", delta: "ok" };
        yield { type: "done" };
      },
    };
    const link = new MockChatLink({ operator: chat, sre: chat });
    const adapters = renderWith(<OperatorPage />, testAdapters({ chat: link, conversations: link.store }));
    const setContext = vi.spyOn(adapters.voice, "setContext");
    const w = await wall();
    await userEvent.click(await within(w).findByRole("button", { name: /^CH-11 Kids A/ }));
    expect(screen.getByText(/Asking about CH-11 Kids A/)).toBeTruthy();
    expect(setContext).toHaveBeenLastCalledWith(
      expect.objectContaining({ console: "operator", source_id: "CH-11-A", channels: expect.arrayContaining(["CH-11"]) }),
    );
    await userEvent.type(screen.getByLabelText("Message MIVA"), "What's wrong?{Enter}");
    await screen.findByText("ok");
    expect(seen).toEqual([{ console: "operator", source_id: "CH-11-A" }]);
    await userEvent.click(screen.getByRole("button", { name: "Stop asking about this source" }));
    expect(screen.queryByText(/Asking about/)).toBeNull();
  });

  it("approving at a playout-lead desk switches CH-04 to B on the wall", async () => {
    renderWith(<OperatorPage />);
    const card = await screen.findByRole("region", { name: "Waiting for your approval" });
    await userEvent.click(within(card).getByRole("button", { name: "Approve" }));
    const w = await wall();
    await waitFor(() => expect(within(w).getByRole("button", { name: /^CH-04 Sports B, on air/ })).toBeTruthy(), { timeout: 2000 });
    expect(within(w).getByRole("button", { name: /^CH-04 Sports A, alarm/ })).toBeTruthy();
    await waitFor(() => expect(screen.queryByRole("region", { name: "Waiting for your approval" })).toBeNull(), { timeout: 2000 });
  });

  it("shows when the source feed is down", async () => {
    const adapters = testAdapters();
    adapters.sources = { list: () => Promise.reject(new Error("multiviewer unreachable")), subscribe: (_c, s) => (s?.("offline"), () => {}) };
    renderWith(<OperatorPage />, adapters);
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Sources unavailable: multiviewer unreachable");
  });
});

describe("SourcePage", () => {
  it("shows the A/B pair, readings and the history for a source", async () => {
    renderWith(<SourcePage sourceId="CH-04-A" />);
    expect(await screen.findByRole("heading", { level: 1, name: "CH-04 Sports A: audio 180 ms late" })).toBeTruthy();
    await waitFor(() => expect(screen.getByRole("region", { name: "CH-04 Sports B" })).toBeTruthy());
    expect(screen.getByText("B is clean and standing by.", { exact: false })).toBeTruthy();
    expect(screen.getByRole("img", { name: /A: now 1\d\d ms; B: now -?\d ms/ })).toBeTruthy();
    expect(screen.getByText(/Encoder ENC-A1 failed/)).toBeTruthy();
  });

  it("asks MIVA about the source and approves from the thread", async () => {
    renderWith(<SourcePage sourceId="CH-04-A" />);
    await screen.findByRole("heading", { level: 1, name: /CH-04 Sports A/ });
    await userEvent.click(await screen.findByRole("button", { name: "What's wrong?" }));
    expect(await screen.findByText(/audio is out of sync with the picture/)).toBeTruthy();
    const card = await screen.findByRole("region", { name: "Waiting for your approval" });
    await act(async () => {
      await userEvent.click(within(card).getByRole("button", { name: "Approve" }));
    });
    await waitFor(() => expect(screen.getByText(/B is on air and is clean/)).toBeTruthy(), { timeout: 2000 });
  });

  it("says so when the source does not exist", async () => {
    renderWith(<SourcePage sourceId="NOPE" />);
    expect(await screen.findByRole("heading", { level: 1, name: "Source not found" })).toBeTruthy();
  });
});
