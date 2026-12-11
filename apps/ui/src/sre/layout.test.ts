import { describe, expect, it } from "vitest";
import type { WidgetSpec } from "../contracts";
import { DEFAULT_LAYOUT, add, addCustom, move, remove, resize, sanitize } from "./layout";
import { KNOWN_TYPES } from "./widgets/registry";

const ids = (l = DEFAULT_LAYOUT) => l.widgets.map((w) => w.id);
const spec: WidgetSpec = { id: "w-1", title: "SEV2 by channel", source: "incidents", filter: { severity: ["SEV2"], window: "7d" }, group_by: "channel", viz: "bars" };

describe("layout", () => {
  it("moves a widget to another widget's slot", () => {
    const l = move(DEFAULT_LAYOUT, "approvals", "bridges");
    expect(ids(l).slice(0, 5)).toEqual(["kpis", "calls", "phoneControls", "approvals", "bridges"]);
  });

  it("ignores moves onto itself or unknown ids", () => {
    expect(move(DEFAULT_LAYOUT, "kpis", "kpis")).toBe(DEFAULT_LAYOUT);
    expect(move(DEFAULT_LAYOUT, "nope", "kpis")).toBe(DEFAULT_LAYOUT);
  });

  it("steps width through the allowed spans and clamps at the ends", () => {
    const span = (l: typeof DEFAULT_LAYOUT, id: string) => l.widgets.find((w) => w.id === id)!.span;
    expect(span(resize(DEFAULT_LAYOUT, "bridges", 1), "bridges")).toBe(8);
    expect(span(resize(DEFAULT_LAYOUT, "bridges", -1), "bridges")).toBe(6);
    expect(span(resize(DEFAULT_LAYOUT, "kpis", 1), "kpis")).toBe(12);
    let l = DEFAULT_LAYOUT;
    for (let i = 0; i < 10; i++) l = resize(l, "add", -1);
    expect(span(l, "add")).toBe(3);
  });

  it("adds new widgets before the add tile", () => {
    const l = add(DEFAULT_LAYOUT, "channels", 4, "x1");
    expect(ids(l).slice(-2)).toEqual(["x1", "add"]);
  });

  it("adds a custom widget once and removes its spec with it", () => {
    let l = addCustom(DEFAULT_LAYOUT, spec);
    l = addCustom(l, spec);
    expect(l.widgets.filter((w) => w.type === "custom:w-1")).toHaveLength(1);
    expect(l.custom).toHaveLength(1);
    const placed = l.widgets.find((w) => w.type === "custom:w-1")!;
    l = remove(l, placed.id);
    expect(l.custom).toHaveLength(0);
    expect(l.widgets.some((w) => w.type === "custom:w-1")).toBe(false);
  });

  it("sanitizes stored layouts: drops unknown types and bad spans, falls back to default", () => {
    expect(sanitize(null, KNOWN_TYPES)).toBe(DEFAULT_LAYOUT);
    const stored = {
      version: 1 as const,
      widgets: [
        { id: "a", type: "bridges", span: 7 },
        { id: "b", type: "gone", span: 5 },
        { id: "c", type: "trend", span: 11 },
        { id: "d", type: "custom:w-1", span: 5 },
        { id: "e", type: "custom:orphan", span: 5 },
      ],
      custom: [spec],
    };
    expect(sanitize(stored, KNOWN_TYPES).widgets.map((w) => w.id)).toEqual(["a", "d"]);
    expect(sanitize({ ...stored, widgets: [{ id: "x", type: "gone", span: 5 }] }, KNOWN_TYPES)).toBe(DEFAULT_LAYOUT);
  });
});
