/** Pure helpers for the operator wall: labels, alarm wording, tile arrangement. */
import type { AlarmKind, SourceAlarm, SourceState, WallLayout } from "../contracts";
import { compactSeconds } from "../lib/format";

export type WallView = "wall" | "grid" | "alarms";

export interface TilePlacement {
  source: SourceState;
  col: number; // 1-based
  row: number;
  w: number;
  h: number;
}

/** "CH-04 Sports A", "LINK-1 Stadium feed" */
export function sourceLabel(s: Pick<SourceState, "id" | "channel" | "name" | "side">): string {
  return `${s.channel ?? s.id} ${s.name}${s.side ? ` ${s.side}` : ""}`;
}

const PHRASE: Record<AlarmKind, string> = {
  lipsync: "is out of lip-sync",
  loudness: "is too loud",
  black: "is black",
  freeze: "is frozen",
  silence: "is silent",
  subtitles: "has no subtitles",
  no_signal: "has no signal",
  macroblocking: "is breaking up into blocks",
};

export const ALARM_NAME: Record<AlarmKind, string> = {
  lipsync: "lip-sync",
  loudness: "loudness",
  black: "black",
  freeze: "freeze",
  silence: "silence",
  subtitles: "no subtitles",
  no_signal: "no signal",
  macroblocking: "macroblocking",
};

/** Short badge on the tile, e.g. "LIP-SYNC +180 ms", "BLACK 0:12". */
export function alarmBadge(a: SourceAlarm, now: number): string {
  const dur = compactSeconds((now - Date.parse(a.since)) / 1000);
  switch (a.kind) {
    case "lipsync":
      return `LIP-SYNC ${a.value ?? ""}`.trim();
    case "loudness":
      return `LOUD ${a.value ?? ""}`.trim();
    case "black":
      return `BLACK ${dur}`;
    case "freeze":
      return `FROZEN ${dur}`;
    case "silence":
      return `SILENCE ${dur}`;
    case "subtitles":
      return "NO SUBTITLES";
    case "no_signal":
      return "NO SIGNAL";
    case "macroblocking":
      return `BLOCKY ${dur}`;
  }
}

const SEV_RANK = { critical: 0, warning: 1 } as const;

/** Every alarm with its source, worst first, then oldest first. */
export function activeAlarms(sources: SourceState[]): { source: SourceState; alarm: SourceAlarm }[] {
  return sources
    .flatMap((source) => source.alarms.map((alarm) => ({ source, alarm })))
    .sort(
      (a, b) =>
        SEV_RANK[a.alarm.severity] - SEV_RANK[b.alarm.severity] ||
        Number(b.source.on_air) - Number(a.source.on_air) ||
        Date.parse(a.alarm.since) - Date.parse(b.alarm.since),
    );
}

/** Headline for the wall: the worst problem, and whether MIVA has it. */
export function wallHeadline(sources: SourceState[], onWall: ReadonlySet<string>): { title: string; sub: string } {
  const alarms = activeAlarms(sources);
  const wallAlarms = alarms.filter((a) => onWall.has(a.source.id)).length;
  if (!alarms.length) return { title: "All sources clean", sub: "No alarms on the wall. Tap a tile to ask MIVA about a source." };
  const { source, alarm } = alarms[0];
  const handled = alarm.incident_id || alarm.miva_note ? "; MIVA is on it" : "";
  return {
    title: `${sourceLabel(source)} ${PHRASE[alarm.kind]}${handled}`,
    sub: `${wallAlarms} ${wallAlarms === 1 ? "alarm" : "alarms"} on the wall${
      alarms.length > wallAlarms ? `, ${alarms.length - wallAlarms} more off it` : ""
    }. Tap a tile to ask MIVA about that source.`,
  };
}

/** Where each tile goes for the chosen view. */
export function arrangeTiles(
  view: WallView,
  layout: WallLayout | null,
  byId: ReadonlyMap<string, SourceState>,
  all: SourceState[],
): { columns: number; tiles: TilePlacement[] } {
  if (view === "wall" && layout) {
    const tiles = layout.cells
      .map((c) => {
        const source = byId.get(c.source_id);
        return source ? { source, col: c.x + 1, row: c.y + 1, w: c.w, h: c.h } : null;
      })
      .filter((t): t is TilePlacement => !!t);
    return { columns: layout.columns, tiles };
  }
  const list =
    view === "alarms"
      ? activeAlarms(all)
          .map((a) => a.source)
          .filter((s, i, arr) => arr.indexOf(s) === i)
      : (layout?.cells.map((c) => byId.get(c.source_id)).filter((s): s is SourceState => !!s) ?? all);
  const columns = 4;
  return { columns, tiles: list.map((source, i) => ({ source, col: (i % columns) + 1, row: Math.floor(i / columns) + 1, w: 1, h: 1 })) };
}

/** Sources grouped for the side list, alarms first inside each group. */
export function groupSources(sources: SourceState[], filter = ""): { name: string; total: number; items: SourceState[] }[] {
  const q = filter.trim().toLowerCase();
  const rank = (s: SourceState) => (s.status === "critical" ? 0 : s.status === "warning" ? 1 : s.status === "ok" ? 2 : 3);
  const groups = new Map<string, SourceState[]>();
  for (const s of sources) groups.set(s.group, [...(groups.get(s.group) ?? []), s]);
  return [...groups].map(([name, items]) => ({
    name,
    total: items.length,
    items: items
      .filter((s) => !q || `${s.id} ${s.name} ${s.channel ?? ""}`.toLowerCase().includes(q))
      .sort((a, b) => rank(a) - rank(b)),
  }));
}

/** dBFS peak to a 0..100 meter height. */
export function meterPct(db: number): number {
  return Math.max(0, Math.min(100, ((db + 60) / 60) * 100));
}

/** Peak-meter colours: amber above -9 dBFS, red above -3 dBFS. */
export function meterTone(db: number): "ok" | "warn" | "bad" {
  return db > -3 ? "bad" : db > -9 ? "warn" : "ok";
}
