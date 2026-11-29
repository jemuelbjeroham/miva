import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { MockSreData } from "../adapters/mock/mockAdapters";
import { AdaptersProvider } from "../state/adapters";
import { testAdapters } from "../testing/mockAdapters";
import { SummaryReview, fromForm, toForm } from "./SummaryReview";

function setup(sre = new MockSreData(Date.now, 0, 0)) {
  const adapters = testAdapters({ sre });
  render(
    <AdaptersProvider adapters={adapters}>
      <SummaryReview />
    </AdaptersProvider>,
  );
  return { sre, adapters };
}

const card = () => screen.findByRole("region", { name: "Meeting summary for INC-2038" });

describe("SummaryReview", () => {
  it("shows the drafted summary for review", async () => {
    setup();
    expect(await screen.findByRole("heading", { name: "1 meeting summary to review" })).toBeTruthy();
    const c = await card();
    expect((within(c).getByLabelText("Headline") as HTMLInputElement).value).toMatch(/^CH-02 News 24 ad breaks/);
    expect(within(c).getByText(/from 46 transcript lines/)).toBeTruthy();
    expect(within(c).getByRole("button", { name: "Approve summary" })).toBeTruthy();
  });

  it("approves the SRE's edits, then leaves the queue", async () => {
    const { sre, adapters } = setup();
    const c = await card();
    const root = within(c).getByLabelText(/Root cause/);
    await userEvent.clear(root);
    await userEvent.type(root, "Normalisation off in the new playlist template.");
    await userEvent.type(within(c).getByLabelText(/Follow-ups/), "\nSam: audit the other templates");
    await userEvent.click(within(c).getByRole("button", { name: "Approve with edits" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: /Meeting summary for/ })).toBeNull());
    const [{ incident_id, summary }] = sre.approved;
    expect(incident_id).toBe("INC-2038");
    expect(summary.root_cause).toBe("Normalisation off in the new playlist template.");
    expect(summary.follow_ups).toHaveLength(3);
    const events = adapters.logs.records.map((r) => r.event);
    expect(events).toContain("summary.approved");
    expect(JSON.stringify(adapters.logs.records)).not.toMatch(/playlist template/); // never the text itself
  });

  it("undo puts the draft back", async () => {
    setup();
    const c = await card();
    await userEvent.type(within(c).getByLabelText("Headline"), " (edited)");
    await userEvent.click(within(c).getByRole("button", { name: "Undo edits" }));
    expect((within(c).getByLabelText("Headline") as HTMLInputElement).value).not.toMatch(/edited/);
    expect(within(c).getByRole("button", { name: "Approve summary" })).toBeTruthy();
  });

  it("refuses an empty headline and shows a failed approval", async () => {
    const sre = new MockSreData(Date.now, 0, 0);
    sre.approveSummary = () => Promise.reject(new Error("no summary is waiting for review on INC-2038"));
    setup(sre);
    const c = await card();
    const headline = within(c).getByLabelText("Headline");
    await userEvent.clear(headline);
    await userEvent.click(within(c).getByRole("button", { name: "Approve with edits" }));
    expect(within(c).getByRole("alert").textContent).toBe("The headline can't be empty.");
    await userEvent.type(headline, "CH-02 loud ad breaks");
    await userEvent.click(within(c).getByRole("button", { name: "Approve with edits" }));
    expect((await within(c).findByRole("alert")).textContent).toMatch(/no summary is waiting/);
  });

  it("renders nothing when the queue is empty", async () => {
    const sre = new MockSreData(Date.now, 0, 0);
    sre.summaries = async () => [];
    const { adapters } = setup(sre);
    await waitFor(() => expect(adapters.logs.records.some((r) => r.event === "load.ok")).toBe(true));
    expect(screen.queryByRole("region", { name: "Meeting summaries to review" })).toBeNull();
  });
});

describe("summary form", () => {
  it("round-trips and turns blanks into nulls and lines into lists", () => {
    const s = { headline: "h", what_happened: "w", impact: "", root_cause: null, resolution: "r", what_worked: ["a"], follow_ups: [] };
    expect(fromForm(toForm(s))).toEqual(s);
    const f = { ...toForm(s), root_cause: "  ", follow_ups: "x\n\n  y  \n" };
    expect(fromForm(f)).toMatchObject({ root_cause: null, follow_ups: ["x", "y"] });
    expect(fromForm({ ...f, what_worked: Array(9).fill("z").join("\n") })).toMatch(/8 lines/);
  });
});
