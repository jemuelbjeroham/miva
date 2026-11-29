import { describe, expect, it } from "vitest";
import { LAYOUTS, buildSources } from "../adapters/mock/sampleOperator";
import { parseRoute } from "../App";
import { activeAlarms, alarmBadge, arrangeTiles, groupSources, meterPct, meterTone, sourceLabel, wallHeadline } from "./wall";

const NOW = Date.parse("2026-11-29T22:04:00Z");
const sources = buildSources(NOW);
const byId = new Map(sources.map((s) => [s.id, s]));
const layout = LAYOUTS[0];
const onWall = new Set(layout.cells.map((c) => c.source_id));

describe("wall helpers", () => {
  it("labels sources the way operators say them", () => {
    expect(sourceLabel(byId.get("CH-04-A")!)).toBe("CH-04 Sports A");
    expect(sourceLabel(byId.get("LINK-1")!)).toBe("LINK-1 Stadium feed");
  });

  it("sorts alarms worst first, on-air before off-air", () => {
    expect(activeAlarms(sources).map((a) => a.source.id)).toEqual(["CH-04-A", "LINK-1", "CH-02-A", "CH-11-A"]);
  });

  it("headlines the worst alarm and whether MIVA has it", () => {
    expect(wallHeadline(sources, onWall)).toEqual({
      title: "CH-04 Sports A is out of lip-sync; MIVA is on it",
      sub: "4 alarms on the wall. Tap a tile to ask MIVA about that source.",
    });
    const clean = sources.map((s) => ({ ...s, alarms: [] }));
    expect(wallHeadline(clean, onWall).title).toBe("All sources clean");
    expect(wallHeadline(sources, new Set(["CH-01-A"])).sub).toMatch(/^0 alarms on the wall, 4 more off it/);
  });

  it("formats tile badges", () => {
    const black = byId.get("LINK-1")!.alarms[0];
    expect(alarmBadge(byId.get("CH-04-A")!.alarms[0], NOW)).toBe("LIP-SYNC +180 ms");
    expect(alarmBadge(black, Date.parse(black.since) + 12_000)).toBe("BLACK 12s");
  });

  it("places wall tiles from the multiviewer layout, 1-based", () => {
    const { columns, tiles } = arrangeTiles("wall", layout, byId, sources);
    expect(columns).toBe(4);
    expect(tiles[0]).toMatchObject({ col: 1, row: 1, w: 2, h: 2 });
    expect(tiles[0].source.id).toBe("CH-04-A");
    expect(tiles).toHaveLength(layout.cells.length);
  });

  it("grid view flattens to equal tiles; alarms view lists every alarming source once", () => {
    const grid = arrangeTiles("grid", layout, byId, sources);
    expect(grid.tiles.every((t) => t.w === 1 && t.h === 1)).toBe(true);
    expect(grid.tiles[4]).toMatchObject({ col: 1, row: 2 });
    const alarms = arrangeTiles("alarms", layout, byId, sources);
    expect(alarms.tiles.map((t) => t.source.id)).toEqual(["CH-04-A", "LINK-1", "CH-02-A", "CH-11-A"]);
  });

  it("skips cells whose source is unknown (feed not loaded yet)", () => {
    expect(arrangeTiles("wall", layout, new Map(), []).tiles).toEqual([]);
  });

  it("groups and filters the source list, alarms first", () => {
    const groups = groupSources(sources);
    expect(groups.map((g) => [g.name, g.total])).toEqual([
      ["Playout A", 12],
      ["Playout B (backup)", 12],
      ["Contribution", 4],
    ]);
    expect(groups[0].items[0].id).toBe("CH-04-A");
    expect(groupSources(sources, "stadium").flatMap((g) => g.items.map((s) => s.id))).toEqual(["LINK-1"]);
  });

  it("maps meters", () => {
    expect([meterPct(-60), meterPct(0), meterPct(-90), meterPct(-30)]).toEqual([0, 100, 0, 50]);
    expect([meterTone(-20), meterTone(-6), meterTone(-1)]).toEqual(["ok", "warn", "bad"]);
  });
});

describe("routes", () => {
  it("parses console routes", () => {
    expect(parseRoute("")).toEqual({ page: "sre" });
    expect(parseRoute("#/operator")).toEqual({ page: "operator" });
    expect(parseRoute("#/operator/source/CH-04-A")).toEqual({ page: "source", sourceId: "CH-04-A" });
    expect(parseRoute("#/operator/source/%E0%A4")).toEqual({ page: "operator" });
  });
});
