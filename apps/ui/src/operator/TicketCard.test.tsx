import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReportOutcome, SourceState, TicketFormView } from "../contracts";
import { MockVoice } from "../adapters/mock/mockAdapters";
import { AdaptersProvider } from "../state/adapters";
import { testAdapters } from "../testing/mockAdapters";
import { OperatorPage, voiceContext } from "./OperatorPage";
import { TicketCard } from "./TicketCard";

beforeEach(() => {
  Object.defineProperty(HTMLElement.prototype, "scrollTo", { value: () => {}, configurable: true });
});

const confirming: TicketFormView = {
  status: "confirming",
  values: { channel: "CH-04", side: "A", symptom: "black", started: "2 min ago", on_air: "yes", viewer_impact: "black", tried: "nothing" },
  missing: [],
  readback: "CH-04 side A: black, since 2 min ago, on air. Viewers: black. Tried: nothing.",
  error: null,
};
const outcome: ReportOutcome = {
  incident_id: "INC-7",
  merged: true,
  severity: "SEV1",
  ticket_id: "T-1001",
  ticket_url: null,
  ticket_reused: true,
  related_tickets: [],
  match_score: 0.82,
};

describe("TicketCard", () => {
  it("reads back and sends only when the operator taps Send", async () => {
    const onConfirm = vi.fn(async () => {});
    render(<TicketCard form={confirming} outcome={null} onConfirm={onConfirm} onEdit={vi.fn(async () => {})} onDismiss={() => {}} />);
    const card = screen.getByRole("region", { name: "Fault ticket" });
    expect(within(card).getByText(confirming.readback!)).toBeTruthy();
    expect(within(card).getByText("Check and send")).toBeTruthy();
    expect(onConfirm).not.toHaveBeenCalled();
    await userEvent.click(within(card).getByRole("button", { name: "Send" }));
    expect(onConfirm).toHaveBeenCalledWith(true);
    await userEvent.click(within(card).getByRole("button", { name: "Cancel" }));
    expect(onConfirm).toHaveBeenLastCalledWith(false);
  });

  it("lets the operator correct a field by typing", async () => {
    const onEdit = vi.fn(async () => {});
    render(<TicketCard form={{ ...confirming, status: "filling", values: {}, missing: ["channel"] }} outcome={null} onConfirm={vi.fn()} onEdit={onEdit} onDismiss={() => {}} />);
    const input = screen.getByLabelText("Since");
    await userEvent.type(input, "since 14:02{Enter}");
    expect(onEdit).toHaveBeenCalledWith("started", "since 14:02");
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull();
  });

  it("says when the report joined an open ticket instead of raising a new one", () => {
    render(<TicketCard form={{ ...confirming, status: "sent" }} outcome={outcome} onConfirm={vi.fn()} onEdit={vi.fn()} onDismiss={() => {}} />);
    expect(screen.getByRole("status").textContent).toContain("Same issue as open ticket T-1001");
    expect(screen.getByLabelText("Since")).toHaveProperty("disabled", true);
  });

  it("shows a failed send as nothing raised, with a retry", () => {
    render(<TicketCard form={{ ...confirming, status: "failed", error: "backend 502" }} outcome={null} onConfirm={vi.fn()} onEdit={vi.fn()} onDismiss={() => {}} />);
    expect(screen.getByRole("alert").textContent).toContain("Nothing was raised");
    expect(screen.getByRole("button", { name: "Send again" })).toBeTruthy();
  });
});

describe("voiceContext", () => {
  const src = (id: string, channel: string, status: SourceState["status"], kinds: string[]): SourceState =>
    ({
      id,
      channel,
      side: id.endsWith("B") ? "B" : "A",
      status,
      alarms: kinds.map((k) => ({ kind: k, severity: status === "critical" ? "critical" : "warning", since: "2026-11-30T10:00:00Z", value: null })),
    }) as unknown as SourceState;

  it("sends the wall's channels and its alarms, selected source first, capped", () => {
    const sources = [src("CH-01-A", "CH-01", "warning", ["loudness"]), src("CH-04-A", "CH-04", "critical", ["black"]), src("CH-09-A", "CH-09", "ok", [])];
    const ctx = voiceContext("CH-01-A", sources, new Set(["CH-01-A", "CH-04-A"]));
    expect(ctx.channels).toEqual(["CH-01", "CH-04"]);
    expect(ctx.alarms?.map((a) => a.source_id)).toEqual(["CH-01-A", "CH-04-A"]);
    const many = Array.from({ length: 30 }, (_, i) => src(`CH-${i}-A`, `CH-${i}`, "critical", ["black"]));
    expect(voiceContext(null, many, new Set()).alarms).toHaveLength(20);
  });
});

describe("operator voice intake (sample mode)", () => {
  it("MIVA fills the card by asking, then the operator sends it", async () => {
    const adapters = testAdapters({ voice: new MockVoice(0) });
    render(
      <AdaptersProvider adapters={adapters}>
        <OperatorPage initialSelected="CH-04-A" />
      </AdaptersProvider>,
    );
    await screen.findByRole("region", { name: "Multiview wall" });
    await userEvent.click(screen.getByRole("button", { name: /talk/i }));
    const card = await screen.findByRole("region", { name: "Fault ticket" });
    await waitFor(() => expect(within(card).getByText("Check and send")).toBeTruthy());
    expect((within(card).getByLabelText("Channel") as HTMLInputElement).value).toBe("CH-04");
    await act(async () => userEvent.click(within(card).getByRole("button", { name: "Send" })));
    await waitFor(() => expect(within(card).getByRole("status").textContent).toContain("Ticket T-1042 raised"));
    expect(adapters.logs.records.some((r) => r.event === "ticket.send")).toBe(true);
    expect(JSON.stringify(adapters.logs.records)).not.toContain("picture frozen");
  });
});
