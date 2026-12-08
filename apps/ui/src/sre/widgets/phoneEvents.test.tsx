import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { CloudEvent, PhoneEventFrame } from "../../contracts";
import { MockPhoneEvents } from "../../adapters/mock/mockPhoneEvents";
import { applyPhoneFrame } from "../../state/hooks";
import { describe as describeEvent, maskNumber, PhoneEventsWidget } from "./phoneEvents";

const NOW = Date.parse("2026-12-08T12:00:00Z");

function played() {
  const frames: PhoneEventFrame[] = [];
  new MockPhoneEvents(() => NOW, 0).subscribe((f) => frames.push(f));
  return frames.reduce((s, f) => applyPhoneFrame(s, f), { items: [], stats: null } as ReturnType<typeof applyPhoneFrame>);
}

function ev(type: string, data: Record<string, unknown>): CloudEvent {
  return { specversion: "1.0", id: "e", source: "miva-edge", type: `com.miva.${type}`, subject: "call/c-1", time: new Date(NOW).toISOString(), datacontenttype: "application/json", seq: 1, data };
}

describe("phone events", () => {
  it("folds frames into one feed: newest first, each event once, late lanes added", () => {
    const feed = played();
    expect(feed.items[0].event.type).toBe("com.miva.contacts.synced.v1");
    expect(new Set(feed.items.map((i) => i.event.id)).size).toBe(feed.items.length);
    const incoming = feed.items.find((i) => i.event.type === "com.miva.call.incoming.v1")!;
    expect(incoming.lanes).toEqual(["direct", "kafka"]);
    expect(feed.stats?.duplicates).toBeGreaterThan(0);
    const again = applyPhoneFrame(feed, { type: "event", item: feed.items[0] });
    expect(again.items.length).toBe(feed.items.length);
  });

  it("masks numbers and never shows keypad digits", () => {
    expect(maskNumber("+919845001234")).toBe("•••• 1234");
    expect(describeEvent(ev("call.incoming.v1", { number: "+919845001234", name: null })).text).toBe("Incoming call from •••• 1234");
    const keys = describeEvent(ev("call.dtmf_sent.v1", { digits: "4321" }));
    expect(`${keys.text} ${keys.detail}`).not.toContain("4321");
  });

  it("shows both lanes' status, the counts and the events", () => {
    const feed = played();
    render(<PhoneEventsWidget {...feed} link="live" />);
    expect(screen.getByText("Live stream")).toBeTruthy();
    expect(screen.getAllByText("Live").length).toBe(2);
    expect(screen.getByText(/Missed call from •••• 2345/)).toBeTruthy();
    expect(screen.queryByText(/9845001234/)).toBeNull();
    expect(screen.getAllByText("Kafka").length).toBeGreaterThan(1);
  });

  it("says when nothing has happened yet", () => {
    render(<PhoneEventsWidget items={[]} stats={null} link="connecting" />);
    expect(screen.getByText(/No phone events yet/)).toBeTruthy();
  });
});
