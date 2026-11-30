import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { ConversationInfo } from "../contracts";
import { ConversationsPanel } from "./ConversationsPanel";

const NOW = Date.parse("2026-11-30T21:30:00Z");
const conv = (id: string, over: Partial<ConversationInfo> = {}): ConversationInfo => ({
  conversation_id: id,
  console: "sre",
  seat: "console:unverified",
  title: "CH-04 A black, T-1001",
  title_by_user: false,
  status: "closed",
  description: "Operator reported black on CH-04 A; MIVA raised ticket T-1001.",
  turns: 9,
  compacted_through: 9,
  compactions: 1,
  created_at: "2026-11-30T21:00:00Z",
  updated_at: "2026-11-30T21:20:00Z",
  compacted_at: "2026-11-30T21:20:00Z",
  closed_at: "2026-11-30T21:20:00Z",
  ...over,
});

function setup(items: ConversationInfo[] | null, extra: Partial<Parameters<typeof ConversationsPanel>[0]> = {}) {
  const p = {
    items,
    error: null,
    currentId: null,
    now: NOW,
    onOpen: vi.fn(),
    onRename: vi.fn().mockResolvedValue(undefined),
    onDelete: vi.fn().mockResolvedValue(undefined),
    ...extra,
  };
  render(<ConversationsPanel {...p} />);
  return p;
}

describe("ConversationsPanel", () => {
  it("lists closed chats with their description, and open ones as in progress", () => {
    setup([conv("CONV-000000000001"), conv("CONV-000000000002", { status: "open", description: null, title: "New conversation", turns: 3 })], {
      currentId: "CONV-000000000002",
    });
    expect(screen.getByText(/MIVA raised ticket T-1001/)).toBeTruthy();
    expect(screen.getByText("In progress · 3 messages")).toBeTruthy();
    expect(screen.getByText("On screen")).toBeTruthy();
    expect(screen.getAllByText("10m ago")).toHaveLength(2);
  });

  it("shows an empty state and a load error", () => {
    setup([], { error: "HTTP 502" });
    expect(screen.getByText(/No conversations yet/)).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("HTTP 502");
  });

  it("opens a conversation from its title", async () => {
    const p = setup([conv("CONV-000000000001")]);
    await userEvent.click(screen.getByRole("button", { name: "CH-04 A black, T-1001" }));
    expect(p.onOpen).toHaveBeenCalledWith("CONV-000000000001");
  });

  it("renames inline; Escape or an unchanged name does nothing", async () => {
    const p = setup([conv("CONV-000000000001")]);
    await userEvent.click(screen.getByRole("button", { name: "Rename CH-04 A black, T-1001" }));
    const input = screen.getByLabelText("Conversation name");
    await userEvent.clear(input);
    await userEvent.type(input, "Night shift CH-04{Enter}");
    expect(p.onRename).toHaveBeenCalledWith("CONV-000000000001", "Night shift CH-04");
    await userEvent.click(screen.getByRole("button", { name: /^Rename/ }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(p.onRename).toHaveBeenCalledTimes(1);
  });

  it("deletes only after the inline confirmation, and shows a failure", async () => {
    const p = setup([conv("CONV-000000000001")], { onDelete: vi.fn().mockRejectedValue(new Error("conversation not found")) });
    await userEvent.click(screen.getByRole("button", { name: "Delete CH-04 A black, T-1001" }));
    const confirm = screen.getByRole("group", { name: "Confirm delete" });
    await userEvent.click(within(confirm).getByRole("button", { name: "Keep" }));
    expect(p.onDelete).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Delete CH-04 A black, T-1001" }));
    await userEvent.click(within(screen.getByRole("group", { name: "Confirm delete" })).getByRole("button", { name: "Delete" }));
    expect(p.onDelete).toHaveBeenCalledWith("CONV-000000000001");
    expect((await screen.findByRole("alert")).textContent).toContain("conversation not found");
  });

  it("renders titles and descriptions as text, never markup", () => {
    setup([conv("CONV-000000000001", { title: "<img src=x onerror=alert(1)>", description: "<b>bold</b>" })]);
    expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
  });
});
