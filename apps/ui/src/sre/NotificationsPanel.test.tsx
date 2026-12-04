import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { MockSreData } from "../adapters/mock/mockAdapters";
import { AdaptersProvider } from "../state/adapters";
import { useTriage } from "../state/hooks";
import { testAdapters } from "../testing/mockAdapters";
import { NotificationsBell, NotificationsPanel, askPrompt, type NotificationsTab } from "./NotificationsPanel";
import { actionLabel } from "./TriageNotices";

function Harness({ onAskMiva }: { onAskMiva: (p: string) => void }) {
  const triage = useTriage(0);
  const [tab, setTab] = useState<NotificationsTab | null>(null);
  return (
    <>
      <NotificationsBell notices={triage.data} open={tab !== null} onToggle={() => setTab((t) => (t ? null : "notifications"))} />
      {tab && <NotificationsPanel now={Date.now()} tab={tab} onTab={setTab} onClose={() => setTab(null)} onAskMiva={onAskMiva} triage={triage} />}
    </>
  );
}

function setup(sre = new MockSreData(Date.now, 0, 0)) {
  const adapters = testAdapters({ sre });
  const ask = vi.fn();
  render(
    <AdaptersProvider adapters={adapters}>
      <Harness onAskMiva={ask} />
    </AdaptersProvider>,
  );
  return { sre, adapters, ask };
}

const card = (name: RegExp) => screen.findByRole("listitem", { name });
const openPanel = async () => userEvent.click(await screen.findByRole("button", { name: /^Notifications: 3 open, 1 needs you$/ }));

describe("Notifications", () => {
  it("is a bell with the open count, not a widget; the panel shows what MIVA ignored, asks and saw", async () => {
    setup();
    expect(screen.queryByRole("dialog", { name: "Notifications" })).toBeNull();
    await openPanel();
    const panel = screen.getByRole("dialog", { name: "Notifications" });
    const ignored = await card(/Ignored as a duplicate/);
    expect(within(ignored).getByText("×3")).toBeTruthy();
    expect(within(ignored).getByRole("button", { name: "Not a duplicate: raise ticket" })).toBeTruthy();
    const asked = await card(/MIVA needs you/);
    expect(within(asked).getByText(/If nobody answers, MIVA will treat it as “new issue”/)).toBeTruthy();
    expect(within(panel).getByRole("button", { name: "Dismiss all" })).toBeTruthy();
  });

  it("dismiss all keeps MIVA's decisions, empties the bell and fills the history", async () => {
    const { adapters } = setup();
    await openPanel();
    await userEvent.click(await screen.findByRole("button", { name: "Dismiss all" }));
    expect((await screen.findByRole("status")).textContent).toMatch(/Settled 3 notices the way MIVA decided/);
    await waitFor(() => expect(screen.getByRole("button", { name: "Notifications" })).toBeTruthy());
    const asked = await card(/MIVA needs you/);
    expect(within(asked).getByText(/opened INC-/)).toBeTruthy(); // its default: a new issue
    await userEvent.click(screen.getByRole("tab", { name: "History" }));
    const items = within(await screen.findByRole("list", { name: "Your history" })).getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(within(items[0]).getByText("Dismiss all")).toBeTruthy();
    expect(JSON.stringify(adapters.logs.records)).not.toMatch(/playout output black/); // ids and counts only
  });

  it("a decision is reverted from the history, once; the notice opens again", async () => {
    setup();
    await openPanel();
    const ignored = await card(/Ignored as a duplicate/);
    await userEvent.click(within(ignored).getByRole("button", { name: "Dismiss" }));
    await userEvent.click(screen.getByRole("tab", { name: "History" }));
    const list = await screen.findByRole("list", { name: "Your history" });
    await userEvent.click(within(list).getByRole("button", { name: "Revert" }));
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(2));
    expect(within(list).queryByRole("button", { name: "Revert" })).toBeNull();
    expect(within(list).getByText(/Reverted \d/)).toBeTruthy();
    await userEvent.click(screen.getByRole("tab", { name: "Notifications" }));
    const again = await card(/Ignored as a duplicate/);
    expect(within(again).getByRole("button", { name: "Dismiss" })).toBeTruthy();
  });

  it("anything that can't be reverted here goes to MIVA as a question built from ids", async () => {
    const { ask } = setup();
    await openPanel();
    await userEvent.click(within(await card(/Ignored as a duplicate/)).getByRole("button", { name: "Not a duplicate: raise ticket" }));
    await userEvent.click(screen.getByRole("tab", { name: "History" }));
    const list = await screen.findByRole("list", { name: "Your history" });
    expect(within(list).queryByRole("button", { name: "Revert" })).toBeNull();
    await userEvent.click(within(list).getByRole("button", { name: "Ask MIVA" }));
    expect(ask).toHaveBeenCalledWith(expect.stringMatching(/^Please check notice TRI-0002 \(INC-/));
    expect(ask.mock.calls[0][0]).not.toMatch(/playout output black/);
  });

  it("shows a refused decision", async () => {
    const sre = new MockSreData(Date.now, 0, 0);
    sre.decideTriage = () => Promise.reject(new Error("this notice is already resolved"));
    setup(sre);
    await openPanel();
    const asked = await card(/MIVA needs you/);
    await userEvent.click(within(asked).getByRole("button", { name: "New issue" }));
    expect((await within(asked).findByRole("alert")).textContent).toMatch(/already resolved/);
  });

  it("labels the provisional incident's buttons and the approval question", () => {
    const n = { kind: "opened", match: { incident_id: "INC-1" } } as Parameters<typeof actionLabel>[0];
    expect(actionLabel(n, "new")).toBe("Confirm new issue");
    expect(actionLabel(n, "same")).toBe("Same as INC-1: merge");
    const a = { kind: "approval", action: "approved", tool: "restart_pod" } as Parameters<typeof askPrompt>[0];
    expect(askPrompt(a)).toMatch(/^I approved restart_pod earlier/);
  });
});
