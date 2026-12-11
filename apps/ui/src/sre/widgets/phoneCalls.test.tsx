import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { PhoneCallFrame } from "../../contracts";
import { MockPhoneCalls } from "../../adapters/mock/mockPhoneCalls";
import { applyCallFrame, type PhoneCalls } from "../../state/hooks";
import { OwnerNeededBanner, PhoneCallsWidget } from "./phoneCalls";

const NOW = Date.parse("2026-12-09T12:00:00Z");

function played(): Pick<PhoneCalls, "calls" | "lines"> {
  const frames: PhoneCallFrame[] = [];
  new MockPhoneCalls(() => NOW, 0).subscribe((f) => frames.push(f));
  return frames.reduce((s, f) => applyCallFrame(s, f), { calls: [], lines: {} } as Pick<PhoneCalls, "calls" | "lines">);
}

describe("phone calls", () => {
  it("folds frames: newest call first, a call's view replaced in place, a growing turn replaced", () => {
    const feed = played();
    expect(feed.calls.map((c) => c.party)).toEqual(["Asha Rao", "Sam Okafor"]);
    expect(feed.calls[0].status).toBe("waiting_owner");
    const sid = feed.calls[0].session_id;
    expect(feed.lines[sid].map((l) => l.speaker)).toEqual(["miva", "caller", "miva"]);
    const grown = applyCallFrame(feed, { type: "line", call: null, line: { ...feed.lines[sid][1], text: "Hi, Asha again" } });
    expect(grown.lines[sid]).toHaveLength(3);
    expect(grown.lines[sid][1].text).toBe("Hi, Asha again");
  });

  it("shows the call now with its transcript, and earlier calls with their summaries", () => {
    const feed = played();
    render(<PhoneCallsWidget {...feed} link="live" reply={vi.fn()} />);
    expect(screen.getByText("Asking for you", { selector: ".pill" })).toBeTruthy();
    expect(screen.getByText(/Is Jemuel around\?/)).toBeTruthy();
    expect(screen.getByText(/Sam will cover/)).toBeTruthy();
    expect(screen.getAllByText("MIVA").length).toBeGreaterThan(0);
  });

  it("shows the call's form as it fills: values, what is still needed, then submitted", () => {
    const feed = played();
    const { rerender } = render(<PhoneCallsWidget {...feed} link="live" reply={vi.fn()} />);
    expect(screen.getByText("Example report")).toBeTruthy();
    expect(screen.getByText("Filling")).toBeTruthy();
    expect(screen.getByText("about 10 minutes ago")).toBeTruthy();
    expect(screen.getByText("needed")).toBeTruthy();
    const report = feed.calls[0].report!;
    const done = { ...report, submitted: true, fields: report.fields.map((f) => ({ ...f, value: f.value ?? "North" })) };
    const calls = feed.calls.map((c, i) => (i === 0 ? { ...c, report: done } : c));
    rerender(<PhoneCallsWidget calls={calls} lines={feed.lines} link="live" reply={vi.fn()} />);
    expect(screen.getByText("Submitted")).toBeTruthy();
    expect(screen.queryByText("needed")).toBeNull();
  });

  it("asks the owner across the console; Take and Busy go to MIVA and errors show", async () => {
    const feed = played();
    const reply = vi.fn().mockResolvedValueOnce("").mockResolvedValueOnce("that call has ended");
    const { rerender } = render(<OwnerNeededBanner calls={feed.calls} reply={reply} />);
    expect(screen.getByRole("alert").textContent).toMatch(/Asha Rao is asking for you on the phone: Asha from the NOC/);
    fireEvent.click(screen.getByText("I'll take it"));
    await waitFor(() => expect(reply).toHaveBeenCalledWith(feed.calls[0].session_id, "take"));
    fireEvent.click(screen.getByText("I'm busy"));
    await waitFor(() => expect(screen.getByText("that call has ended")).toBeTruthy());
    rerender(<OwnerNeededBanner calls={feed.calls.map((c) => ({ ...c, status: "talking" as const }))} reply={reply} />);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("the sample adapter answers Take with the call's new status", async () => {
    const mock = new MockPhoneCalls(() => NOW, 0);
    const frames: PhoneCallFrame[] = [];
    mock.subscribe((f) => frames.push(f));
    const live = frames.find((f) => f.call?.status === "waiting_owner")!.call!;
    expect(await mock.reply(live.session_id, "take")).toEqual({ ok: true, detail: "take" });
    expect(frames[frames.length - 1].call?.status).toBe("owner_taking");
  });
});

describe("phone calls on a busy console", () => {
  it("never scrolls the page while the transcript grows", () => {
    const feed = played();
    const spy = vi.fn();
    Element.prototype.scrollIntoView = spy;
    const { rerender } = render(<PhoneCallsWidget {...feed} link="live" reply={vi.fn()} />);
    const sid = feed.calls[0].session_id;
    const grown = applyCallFrame(feed, { type: "line", call: null, line: { ...feed.lines[sid][2], turn: 3, text: "Still there?" } });
    rerender(<PhoneCallsWidget {...grown} link="live" reply={vi.fn()} />);
    expect(spy).not.toHaveBeenCalled();
  });
});
