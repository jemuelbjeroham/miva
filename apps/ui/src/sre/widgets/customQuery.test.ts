import { describe, expect, it } from "vitest";
import { seedState } from "../../adapters/mock/sampleData";
import { draftSpec } from "../../adapters/mock/mockAdapters";
import type { WidgetSpec } from "../../contracts";
import { isWidgetSpec, runSpec } from "./customQuery";

const NOW = Date.parse("2026-11-29T22:04:00Z");
const incidents = seedState(NOW).incidents;

describe("runSpec", () => {
  it("counts SEV2s by channel this week, most first", () => {
    const spec = draftSpec("Show SEV2s by channel this week", "w1")!;
    const { rows, total } = runSpec(spec, incidents, NOW);
    expect(total).toBe(incidents.filter((i) => i.severity === "SEV2").length);
    expect(rows[0]).toEqual({ label: "CH-02 News 24", count: 4 });
    expect(rows.map((r) => r.count)).toEqual([...rows.map((r) => r.count)].sort((a, b) => b - a));
  });

  it("applies the time window", () => {
    const spec: WidgetSpec = { id: "w2", title: "t", source: "incidents", filter: { window: "1h" }, group_by: "severity", viz: "bars" };
    const { total } = runSpec(spec, incidents, NOW);
    expect(total).toBe(1); // only INC-2041 (38 min old)
  });

  it("falls back to channel for an unknown group_by", () => {
    const spec = { ...draftSpec("chart by channel", "w3")!, group_by: "password" as never };
    expect(runSpec(spec, incidents, NOW).rows[0].label).toMatch(/^CH-/);
  });
});

describe("isWidgetSpec (chat output is untrusted)", () => {
  const good = draftSpec("table of incidents by owner", "w4")!;
  it("accepts a drafted spec", () => expect(isWidgetSpec(good)).toBe(true));
  it.each([
    ["null", null],
    ["bad id", { ...good, id: "<script>" }],
    ["other source", { ...good, source: "logs" }],
    ["unknown viz", { ...good, viz: "html" }],
    ["unknown window", { ...good, filter: { window: "1y" } }],
    ["long title", { ...good, title: "x".repeat(200) }],
  ])("rejects %s", (_n, value) => expect(isWidgetSpec(value)).toBe(false));
});

describe("draftSpec", () => {
  it("reads severity, grouping, window and chart type", () => {
    expect(draftSpec("table of SEV1 incidents by status in the last hour", "a")).toMatchObject({
      filter: { severity: ["SEV1"], window: "1h" },
      group_by: "status",
      viz: "table",
    });
    expect(draftSpec("how many SEV3 this week", "b")).toMatchObject({ viz: "stat", filter: { window: "7d" } });
  });
  it("returns null for a non-widget question", () => expect(draftSpec("summarise INC-2041")).toBeNull());
});
