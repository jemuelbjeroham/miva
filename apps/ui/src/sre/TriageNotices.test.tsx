import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { MockSreData } from "../adapters/mock/mockAdapters";
import { AdaptersProvider } from "../state/adapters";
import { testAdapters } from "../testing/mockAdapters";
import { TriageNotices, actionLabel } from "./TriageNotices";

function setup(sre = new MockSreData(Date.now, 0, 0)) {
  const adapters = testAdapters({ sre });
  render(
    <AdaptersProvider adapters={adapters}>
      <TriageNotices />
    </AdaptersProvider>,
  );
  return { sre, adapters };
}

const card = (name: RegExp) => screen.findByRole("listitem", { name });

describe("TriageNotices", () => {
  it("shows what MIVA ignored, what it asks, and what the watcher saw", async () => {
    setup();
    expect(await screen.findByRole("region", { name: "MIVA notices" })).toBeTruthy();
    expect(screen.getByText(/1 needs you/)).toBeTruthy();
    const ignored = await card(/Ignored as a duplicate/);
    expect(within(ignored).getByText(/Attached to/)).toBeTruthy();
    expect(within(ignored).getByText("×3")).toBeTruthy();
    expect(within(ignored).getByRole("button", { name: "Not a duplicate: raise ticket" })).toBeTruthy();
    const asked = await card(/MIVA needs you/);
    expect(within(asked).getByRole("button", { name: "Same as INC-2041" })).toBeTruthy();
    expect(within(asked).getByText(/If nobody answers, MIVA will treat it as “new issue”/)).toBeTruthy();
    expect(await card(/Mitigated/)).toBeTruthy();
  });

  it("the SRE overrules a duplicate: a ticket is raised and the notice resolves", async () => {
    const { adapters } = setup();
    const ignored = await card(/Ignored as a duplicate/);
    await userEvent.click(within(ignored).getByRole("button", { name: "Not a duplicate: raise ticket" }));
    await waitFor(async () => expect(within(await card(/Ignored as a duplicate/)).getByText(/opened INC-/)).toBeTruthy());
    const events = adapters.logs.records.map((r) => r.event);
    expect(events).toContain("triage.decided");
    expect(JSON.stringify(adapters.logs.records)).not.toMatch(/playout output black/); // ids and actions only
  });

  it("shows a refused decision", async () => {
    const sre = new MockSreData(Date.now, 0, 0);
    sre.decideTriage = () => Promise.reject(new Error("this notice is already resolved"));
    setup(sre);
    const asked = await card(/MIVA needs you/);
    await userEvent.click(within(asked).getByRole("button", { name: "New issue" }));
    expect((await within(asked).findByRole("alert")).textContent).toMatch(/already resolved/);
  });

  it("labels the provisional incident's buttons", () => {
    const n = { kind: "opened", match: { incident_id: "INC-1" } } as Parameters<typeof actionLabel>[0];
    expect(actionLabel(n, "new")).toBe("Confirm new issue");
    expect(actionLabel(n, "same")).toBe("Same as INC-1: merge");
  });
});
