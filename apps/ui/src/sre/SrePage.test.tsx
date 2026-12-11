import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { MemoryLayout, testAdapters } from "../testing/mockAdapters";
import { buildSnapshot, seedState } from "../adapters/mock/sampleData";
import { AdaptersProvider } from "../state/adapters";
import { SrePage, headline } from "./SrePage";

function setup() {
  const adapters = testAdapters();
  render(
    <AdaptersProvider adapters={adapters}>
      <SrePage />
    </AdaptersProvider>,
  );
  return adapters;
}

beforeEach(() => {
  Object.defineProperty(HTMLElement.prototype, "scrollTo", { value: () => {}, configurable: true });
});
afterEach(() => {
  window.location.hash = "";
});

describe("headline", () => {
  it("leads with the SEV1 and the bridges", () => {
    const h = headline(buildSnapshot(seedState(), "24h"));
    expect(h.title).toBe("One SEV1 on CH-04 Sports, two bridges live");
    expect(h.sub).toBe("MIVA is on both bridges. Two actions are waiting for approval.");
  });
});

describe("SrePage", () => {
  it("renders the overview widgets from the data source", async () => {
    setup();
    expect(await screen.findByRole("heading", { level: 1, name: /One SEV1 on CH-04 Sports/ })).toBeTruthy();
    for (const name of ["Live bridges", "MIVA activity", "Open incidents", "Channel health", "Waiting for approval"])
      expect(screen.getByRole("region", { name })).toBeTruthy();
    const bridges = screen.getByRole("region", { name: "Live bridges" });
    expect(within(bridges).getAllByRole("link", { name: /Join in Meet/ })[0].getAttribute("href")).toBe(
      "https://meet.google.com/xqv-mtpr-kwe",
    );
  });

  it("approves an action and drops it from the list", async () => {
    setup();
    const panel = await screen.findByRole("region", { name: "Waiting for approval" });
    await userEvent.click(within(panel).getAllByRole("button", { name: "Approve" })[0]);
    await waitFor(() => expect(within(panel).queryByText("Switch CH-04 to the backup encoder")).toBeNull(), { timeout: 2000 });
  });

  it("drafts a widget from chat and adds it to the dashboard", async () => {
    const adapters = setup();
    await screen.findByRole("region", { name: "Live bridges" });
    await userEvent.type(screen.getByLabelText("Message MIVA"), "Add a widget: SEV2s by channel this week{Enter}");
    const add = await screen.findByRole("button", { name: "Add to dashboard" });
    await userEvent.click(add);
    expect(await screen.findByRole("region", { name: /SEV2 incidents by channel, this week/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: "On the dashboard" })).toBeTruthy();
    const saved = (adapters.layout as MemoryLayout).saved!;
    expect(saved.custom).toHaveLength(1);
  });

  it("customize mode removes a widget and the library can add it back", async () => {
    setup();
    await screen.findByRole("region", { name: "Channel health" });
    await userEvent.click(screen.getByRole("button", { name: "Customize" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove Channel health" }));
    expect(screen.queryByRole("region", { name: "Channel health" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Add Channel health" }));
    expect(screen.getByRole("region", { name: "Channel health" })).toBeTruthy();
  });

  it("toggles push-to-talk", async () => {
    setup();
    await screen.findByRole("region", { name: "Live bridges" });
    const talk = screen.getByRole("button", { name: /Talk to MIVA/ });
    await act(async () => {
      await userEvent.click(talk);
      await new Promise((r) => setTimeout(r, 300));
    });
    expect(screen.getByRole("button", { pressed: true, name: /tap to stop/ })).toBeTruthy();
  });
});

describe("SRE chat conversations", () => {
  it("closing the chat puts its description on the conversations widget; delete removes it", async () => {
    localStorage.clear();
    setup();
    const widget = await screen.findByRole("region", { name: "Conversations with MIVA" });
    expect(within(widget).getByText(/No conversations yet/)).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Message MIVA"), "Summarise open incidents{Enter}");
    await screen.findByText(/running on sample data/);
    // the reply streams in: Close stays disabled until MIVA has finished it
    await waitFor(() => expect(screen.queryByRole("button", { name: "Stop MIVA's reply" })).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: "Close conversation" }));
    await waitFor(() => expect(within(widget).getByText(/Asked MIVA: Summarise open incidents/)).toBeTruthy());
    expect(within(widget).getByRole("button", { name: "Summarise open incidents" })).toBeTruthy();
    await userEvent.click(within(widget).getByRole("button", { name: "Delete Summarise open incidents" }));
    await userEvent.click(within(within(widget).getByRole("group", { name: "Confirm delete" })).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(within(widget).getByText(/No conversations yet/)).toBeTruthy());
  });
});

describe("sreContext", () => {
  it("tells MIVA which widgets are on the dashboard, the range, and the notifications panel when open", async () => {
    const { sreContext } = await import("./SrePage");
    const { DEFAULT_LAYOUT } = await import("./layout");
    const closed = sreContext(DEFAULT_LAYOUT, "24h", false);
    expect(closed).toEqual({ console: "sre", range: "24h", widgets: ["kpis", "calls", "phoneControls", "bridges", "activity", "incidents", "channels", "phone", "conversations", "trend", "approvals"] });
    expect(sreContext(DEFAULT_LAYOUT, "7d", true).widgets?.at(-1)).toBe("notices");
  });
});
