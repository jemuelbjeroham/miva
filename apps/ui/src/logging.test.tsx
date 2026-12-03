/** Both consoles log what people do and what fails, scoped to their console, and never what was said. */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { UiLogRecord } from "./contracts";
import { App } from "./App";
import { AdaptersProvider } from "./state/adapters";
import { testAdapters } from "./testing/mockAdapters";

beforeEach(() => {
  Object.defineProperty(HTMLElement.prototype, "scrollTo", { value: () => {}, configurable: true });
  localStorage.clear();
});
afterEach(() => {
  window.location.hash = "";
});

function renderAt(hash: string, adapters = testAdapters()) {
  window.location.hash = hash;
  render(
    <AdaptersProvider adapters={adapters}>
      <App />
    </AdaptersProvider>,
  );
  return adapters;
}

const find = (records: UiLogRecord[], event: string) => records.filter((r) => r.event === event);

describe("operator console logging", () => {
  it("logs the page view, the sources load, a tile selection and an approval, scoped to the operator console", async () => {
    const { logs } = renderAt("#/operator");
    const wall = await screen.findByRole("region", { name: "Multiview wall" });
    await userEvent.click(await within(wall).findByRole("button", { name: /^CH-11 Kids A/ }));
    const card = await screen.findByRole("region", { name: "Waiting for your approval" });
    await userEvent.click(within(card).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(find(logs.records, "approval.done")).toHaveLength(1));

    expect(find(logs.records, "page.view")[0]).toMatchObject({ console: "operator", fields: { page: "operator" } });
    expect(find(logs.records, "sources.loaded")[0].fields).toMatchObject({ count: 28, alarms: 4 });
    expect(find(logs.records, "wall.select")[0]).toMatchObject({ source_id: "CH-11-A" });
    expect(find(logs.records, "approval.decide")[0].fields).toEqual({ token_ref: "PA-91f…", approved: true, user: "admin" }); // who did it
    expect(logs.records.every((r) => r.console === "operator" && r.session_id === "test-session")).toBe(true);
  });

  it("logs a chat turn by size and source, never by content", async () => {
    const { logs } = renderAt("#/operator/source/CH-04-A");
    await screen.findByRole("heading", { level: 1, name: /CH-04 Sports A/ });
    expect(find(logs.records, "page.view")[0]).toMatchObject({ source_id: "CH-04-A", fields: { page: "source" } });
    const secret = "my phone is 555-0142, what's wrong";
    await userEvent.type(screen.getByLabelText("Message MIVA about this source"), `${secret}{Enter}`);
    await waitFor(() => expect(find(logs.records, "chat.replied")).toHaveLength(1));
    expect(find(logs.records, "chat.sent")[0]).toMatchObject({ source_id: "CH-04-A", fields: { chars: secret.length } });
    const all = JSON.stringify(logs.records);
    expect(all).not.toContain("555-0142");
    expect(all).not.toContain("out of sync"); // MIVA's reply text is not logged either
  });

  it("logs when the source feed fails", async () => {
    const adapters = testAdapters();
    adapters.sources = { list: () => Promise.reject(new Error("multiviewer unreachable")), subscribe: (_c, s) => (s?.("offline"), () => {}) };
    renderAt("#/operator", adapters);
    await screen.findByRole("alert");
    expect(find(adapters.logs.records, "sources.failed")[0]).toMatchObject({ level: "error", fields: { error: "multiviewer unreachable" } });
    expect(find(adapters.logs.records, "link.offline").map((r) => r.fields.what)).toContain("sources");
  });
});

describe("SRE console logging", () => {
  it("logs page view, range change, customize and widget edits, scoped to the SRE console", async () => {
    const { logs } = renderAt("#/sre");
    await screen.findByRole("region", { name: "Channel health" });
    await userEvent.click(screen.getByRole("button", { name: "7d" }));
    await userEvent.click(screen.getByRole("button", { name: "Customize" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove Channel health" }));
    await userEvent.click(screen.getByRole("button", { name: "Add Channel health" }));
    const events = logs.events();
    for (const e of ["page.view", "range.changed", "customize.opened", "widget.removed", "widget.added"]) expect(events).toContain(e);
    expect(find(logs.records, "range.changed")[0].fields).toEqual({ range: "7d", user: "admin" });
    expect(logs.records.every((r) => r.console === "sre")).toBe(true);
  });

  it("logs a drafted widget being added and the approval it decides", async () => {
    const { logs } = renderAt("#/sre");
    await screen.findByRole("region", { name: "Live bridges" });
    await userEvent.type(screen.getByLabelText("Message MIVA"), "Add a widget: SEV2s by channel this week{Enter}");
    await userEvent.click(await screen.findByRole("button", { name: "Add to dashboard" }));
    expect(find(logs.records, "chat.replied")[0].fields.widget).toBeTruthy();
    expect(find(logs.records, "widget.custom_added")[0].fields).toMatchObject({ viz: expect.any(String) });
    const panel = screen.getByRole("region", { name: "Waiting for approval" });
    await userEvent.click(within(panel).getAllByRole("button", { name: "Approve" })[0]);
    await waitFor(() => expect(find(logs.records, "approval.done")).toHaveLength(1));
  });

  it("logs a crash and shows a reload prompt instead of a blank page", async () => {
    const adapters = testAdapters();
    // keep the adapter's methods (a spread would drop them); only the snapshot is broken
    adapters.sre = Object.assign(Object.create(adapters.sre), {
      snapshot: () => Promise.resolve({ kpis: null } as never),
      subscribe: () => () => {},
    }) as typeof adapters.sre;
    const quiet = console.error;
    console.error = () => {};
    try {
      renderAt("#/sre", adapters);
      expect(await screen.findByRole("heading", { name: "Something broke in this console" })).toBeTruthy();
    } finally {
      console.error = quiet;
    }
    expect(find(adapters.logs.records, "ui.crash")).toHaveLength(1);
  });
});
