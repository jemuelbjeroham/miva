import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { PendingAction, VoiceApprovalResult } from "../contracts";
import { MockVoice } from "../adapters/mock/mockAdapters";
import { useNow, useVoiceApprovals } from "../state/hooks";
import { AdaptersProvider } from "../state/adapters";
import { testAdapters } from "../testing/mockAdapters";
import { VoiceApprovals } from "./VoiceApprovals";

/** A voice link that can push approval frames, like the voice agent does. */
class ApprovalVoice extends MockVoice {
  private a = new Set<(p: PendingAction) => void>();
  private r = new Set<(r: VoiceApprovalResult) => void>();
  decisions: [string, boolean][] = [];
  onApproval(cb: (p: PendingAction) => void) {
    this.a.add(cb);
    return () => this.a.delete(cb);
  }
  onApprovalResult(cb: (r: VoiceApprovalResult) => void) {
    this.r.add(cb);
    return () => this.r.delete(cb);
  }
  async decideApproval(token: string, approved: boolean) {
    this.decisions.push([token, approved]);
  }
  ask(p: PendingAction) {
    this.a.forEach((cb) => cb(p));
  }
  result(r: VoiceApprovalResult) {
    this.r.forEach((cb) => cb(r));
  }
}

const pending: PendingAction = {
  token: "tok-1",
  request: { incident_id: "console:s", tool: "restart_pod", args: { channel: "CH-04", system: "source" }, requested_by: "sre" },
  readback: "Run restart_pod (channel=CH-04, system=source)?",
  approver_roles: ["playout_sre", "shift_lead"],
  expires_at: new Date(Date.now() + 120_000).toISOString(),
  risk_tier: "medium",
};

function Harness() {
  const now = useNow(1000);
  const { cards, decide } = useVoiceApprovals(60_000);
  return <VoiceApprovals cards={cards} now={now} onDecide={decide} />;
}

function setup() {
  const voice = new ApprovalVoice(0);
  const adapters = testAdapters({ voice });
  render(
    <AdaptersProvider adapters={adapters}>
      <Harness />
    </AdaptersProvider>,
  );
  return { voice, adapters };
}

describe("VoiceApprovals (human in the loop)", () => {
  it("shows nothing until MIVA asks, then the card; Approve sends the decision", async () => {
    const { voice, adapters } = setup();
    expect(screen.queryByRole("region")).toBeNull();
    act(() => voice.ask(pending));
    const card = await screen.findByRole("region", { name: "Approve restart_pod" });
    expect(within(card).getByText(pending.readback)).toBeTruthy();
    expect(within(card).getByText("Medium risk")).toBeTruthy();
    await userEvent.click(within(card).getByRole("button", { name: "Approve" }));
    expect(voice.decisions).toEqual([["tok-1", true]]);
    act(() => voice.result({ type: "approval_result", token: "tok-1", status: "done", tool: "restart_pod", detail: "" }));
    expect(within(card).getByRole("status").textContent).toContain("Approved and done");
    expect(within(card).queryByRole("button", { name: "Approve" })).toBeNull();
    expect(adapters.logs.records.map((r) => r.event)).toEqual(expect.arrayContaining(["approval.shown", "approval.approve", "approval.result"]));
    expect(JSON.stringify(adapters.logs.records)).not.toContain("channel=CH-04");
  });

  it("Reject sends a rejection and an expired card cannot be approved", async () => {
    const { voice } = setup();
    act(() => voice.ask(pending));
    const card = await screen.findByRole("region", { name: "Approve restart_pod" });
    await userEvent.click(within(card).getByRole("button", { name: "Reject" }));
    expect(voice.decisions).toEqual([["tok-1", false]]);
    act(() => voice.ask({ ...pending, token: "tok-2", expires_at: new Date(Date.now() - 1000).toISOString() }));
    const cards = await screen.findAllByRole("region", { name: "Approve restart_pod" });
    expect(within(cards[1]).getByRole("button", { name: "Approve" })).toHaveProperty("disabled", true);
  });
});

describe("approval cards from the chat", () => {
  it("a card MIVA raised in the chat is decided through the chat, never through voice", async () => {
    const { MockChatLink } = await import("../adapters/mock/mockChat");
    const { MockChat } = await import("../adapters/mock/mockAdapters");
    class ApprovalChat extends MockChatLink {
      cbs = new Set<(p: PendingAction) => void>();
      decisions: [string, boolean][] = [];
      onApproval(cb: (p: PendingAction) => void) {
        this.cbs.add(cb);
        return () => this.cbs.delete(cb);
      }
      async decideApproval(token: string, approved: boolean) {
        this.decisions.push([token, approved]);
      }
    }
    const chat = new ApprovalChat({ sre: new MockChat(0), operator: new MockChat(0) });
    const voice = new ApprovalVoice(0);
    render(
      <AdaptersProvider adapters={testAdapters({ voice, chat, conversations: chat.store })}>
        <Harness />
      </AdaptersProvider>,
    );
    act(() => chat.cbs.forEach((cb) => cb(pending)));
    const card = await screen.findByRole("region", { name: "Approve restart_pod" });
    await userEvent.click(within(card).getByRole("button", { name: "Approve" }));
    expect(chat.decisions).toEqual([["tok-1", true]]);
    expect(voice.decisions).toEqual([]);
  });
});
