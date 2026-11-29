/**
 * Evaluate a MIVA-drafted WidgetSpec against the incidents the console already has. A fixed, whitelisted set of
 * filters and groupings: the spec is data, so nothing a model writes can execute here.
 */
import type { IncidentRow, TimeRange, WidgetSpec } from "../../contracts";

const WINDOW_MS: Record<TimeRange, number> = { "1h": 3600e3, "24h": 24 * 3600e3, "7d": 7 * 24 * 3600e3 };
const GROUPS = new Set<WidgetSpec["group_by"]>(["channel", "severity", "status", "owner"]);

export interface QueryRow {
  label: string;
  count: number;
}

export interface QueryResult {
  rows: QueryRow[];
  total: number;
  matched: IncidentRow[];
}

export function runSpec(spec: WidgetSpec, incidents: IncidentRow[], now: number): QueryResult {
  const since = now - (WINDOW_MS[spec.filter.window] ?? WINDOW_MS["24h"]);
  const f = spec.filter;
  const matched = incidents.filter(
    (i) =>
      Date.parse(i.created_at) >= since &&
      (!f.severity?.length || f.severity.includes(i.severity)) &&
      (!f.status?.length || f.status.includes(i.status)) &&
      (!f.channel?.length || f.channel.includes(i.channel)),
  );
  const key = GROUPS.has(spec.group_by) ? spec.group_by : "channel";
  const counts = new Map<string, number>();
  for (const i of matched) {
    const label = String(key === "channel" ? i.channel : key === "severity" ? i.severity : key === "status" ? i.status : i.owner);
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  const rows = [...counts].map(([label, count]) => ({ label, count })).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  return { rows, total: matched.length, matched };
}

/** Reject anything that isn't a well-formed spec before it reaches the layout (chat output is untrusted). */
export function isWidgetSpec(x: unknown): x is WidgetSpec {
  if (!x || typeof x !== "object") return false;
  const s = x as Partial<WidgetSpec>;
  return (
    typeof s.id === "string" &&
    /^[\w-]{1,64}$/.test(s.id) &&
    typeof s.title === "string" &&
    s.title.length <= 120 &&
    s.source === "incidents" &&
    !!s.filter &&
    ["1h", "24h", "7d"].includes(s.filter.window) &&
    GROUPS.has(s.group_by as WidgetSpec["group_by"]) &&
    ["bars", "table", "stat"].includes(s.viz as string)
  );
}
