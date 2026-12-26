import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { MockSreData } from "../adapters/mock/mockAdapters";
import { AdaptersProvider } from "../state/adapters";
import { testAdapters } from "../testing/mockAdapters";
import { CloseReview } from "./CloseReview";

function setup(sre = new MockSreData(Date.now, 0, 0)) {
  const adapters = testAdapters({ sre });
  render(
    <AdaptersProvider adapters={adapters}>
      <CloseReview />
    </AdaptersProvider>,
  );
  return { sre, adapters };
}

const dialog = () => screen.findByRole("dialog", { name: /Close the incident\?|Close this incident\?/ });

describe("CloseReview", () => {
  it("pops up with what MIVA did and the editable details, and Close and Monitor", async () => {
    setup();
    const d = await dialog();
    expect(within(d).getByText("INC-2035")).toBeTruthy();
    expect(within(d).getByText(/^step 2: .*approved by Tom Okafor$/)).toBeTruthy();
    expect((within(d).getByLabelText("Headline") as HTMLInputElement).value).toMatch(/^CH-09 Music: logo/);
    expect(within(d).getByRole("button", { name: "Close" })).toBeTruthy();
    expect(within(d).getByRole("button", { name: "Monitor" })).toBeTruthy();
  });

  it("Close sends the SRE's edits and the pop-up goes away", async () => {
    const { sre, adapters } = setup();
    const spy = vi.spyOn(sre, "decideClose");
    const d = await dialog();
    const root = within(d).getByLabelText(/Root cause/);
    await userEvent.clear(root);
    await userEvent.type(root, "Template cache not refreshed.");
    await userEvent.click(within(d).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(spy).toHaveBeenCalledWith("INC-2035", "close", expect.objectContaining({ root_cause: "Template cache not refreshed." }));
    expect(await screen.findByText(/INC-2035 closed, ticket T-1039 closed/)).toBeTruthy();
    expect(JSON.stringify(adapters.logs.records)).not.toMatch(/Template cache/); // never the text itself
  });

  it("Monitor keeps it, and it can be closed later from the monitoring bar", async () => {
    const { sre } = setup();
    const spy = vi.spyOn(sre, "decideClose");
    const d = await dialog();
    await userEvent.type(within(d).getByLabelText(/Follow-ups/), "Tom: watch the 23:00 break");
    await userEvent.click(within(d).getByRole("button", { name: "Monitor" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const bar = await screen.findByRole("region", { name: "Incidents under monitoring" });
    await userEvent.click(within(bar).getByRole("button", { name: /INC-2035 .* monitoring · Review and close/ }));
    const again = await dialog();
    expect(within(again).queryByRole("button", { name: "Monitor" })).toBeNull();
    expect((within(again).getByLabelText(/Follow-ups/) as HTMLTextAreaElement).value).toMatch(/Tom: watch/); // edits kept
    await userEvent.click(within(again).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(spy).toHaveBeenLastCalledWith("INC-2035", "close", expect.anything()));
  });

  it("Close waits while MIVA is still on the bridge; a refusal is shown", async () => {
    const sre = new MockSreData(Date.now, 0, 0);
    const [item] = await sre.closeReviews();
    sre.closeReviews = () => Promise.resolve([{ ...item, on_bridge: true, source: "meeting" as const }]);
    setup(sre);
    const d = await dialog();
    expect(within(d).getByText(/MIVA is still on the bridge/)).toBeTruthy();
    expect((within(d).getByRole("button", { name: "Close" }) as HTMLButtonElement).disabled).toBe(true);
    sre.decideClose = () => Promise.reject(new Error("the incident is already closed"));
    await userEvent.click(within(d).getByRole("button", { name: "Monitor" }));
    expect(await within(d).findByRole("alert")).toBeTruthy();
  });

  it("Hide moves a pending one to the bar without deciding", async () => {
    const { sre } = setup();
    const spy = vi.spyOn(sre, "decideClose");
    const d = await dialog();
    await userEvent.click(within(d).getByRole("button", { name: "Hide" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    const bar = await screen.findByRole("region", { name: "Incidents under monitoring" });
    expect(within(bar).getByRole("button", { name: /INC-2035 .* asked · Review and close/ })).toBeTruthy();
    expect(spy).not.toHaveBeenCalled();
  });
});
