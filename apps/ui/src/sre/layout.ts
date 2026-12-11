/** Dashboard layout: pure operations on the list of placed widgets (12-column grid, row order = list order). */
import type { WidgetSpec } from "../contracts";
import type { StoredLayout, WidgetPlacement } from "../adapters/ports";

export const SPANS = [3, 4, 5, 6, 7, 8, 12] as const;

export const DEFAULT_LAYOUT: StoredLayout = {
  version: 1,
  widgets: [
    { id: "kpis", type: "kpis", span: 12 },
    { id: "calls", type: "calls", span: 7 },
    { id: "phoneControls", type: "phoneControls", span: 5 },
    { id: "bridges", type: "bridges", span: 7 },
    { id: "activity", type: "activity", span: 5 },
    { id: "incidents", type: "incidents", span: 7 },
    { id: "channels", type: "channels", span: 5 },
    { id: "phone", type: "phone", span: 7 },
    { id: "conversations", type: "conversations", span: 12 },
    { id: "trend", type: "trend", span: 5 },
    { id: "approvals", type: "approvals", span: 4 },
    { id: "add", type: "add", span: 3 },
  ],
  custom: [],
};

export function move(layout: StoredLayout, fromId: string, toId: string): StoredLayout {
  const from = layout.widgets.findIndex((w) => w.id === fromId);
  const to = layout.widgets.findIndex((w) => w.id === toId);
  if (from < 0 || to < 0 || from === to) return layout;
  const widgets = [...layout.widgets];
  const [w] = widgets.splice(from, 1);
  widgets.splice(to, 0, w);
  return { ...layout, widgets };
}

/** Step the width to the next/previous allowed span. */
export function resize(layout: StoredLayout, id: string, dir: 1 | -1): StoredLayout {
  return {
    ...layout,
    widgets: layout.widgets.map((w) => {
      if (w.id !== id) return w;
      const i = SPANS.findIndex((s) => s >= w.span);
      const next = SPANS[Math.min(SPANS.length - 1, Math.max(0, (i < 0 ? SPANS.length - 1 : i) + dir))];
      return { ...w, span: next };
    }),
  };
}

export function remove(layout: StoredLayout, id: string): StoredLayout {
  const target = layout.widgets.find((w) => w.id === id);
  if (!target) return layout;
  const widgets = layout.widgets.filter((w) => w.id !== id);
  const custom = target.type.startsWith("custom:")
    ? layout.custom.filter((c) => `custom:${c.id}` !== target.type)
    : layout.custom;
  return { ...layout, widgets, custom };
}

/** Add before the "add" tile when there is one, else at the end. */
export function add(layout: StoredLayout, type: string, span: number, uid: string = newId()): StoredLayout {
  const placement: WidgetPlacement = { id: uid, type, span };
  const widgets = [...layout.widgets];
  const at = widgets.findIndex((w) => w.type === "add");
  widgets.splice(at < 0 ? widgets.length : at, 0, placement);
  return { ...layout, widgets };
}

export function addCustom(layout: StoredLayout, spec: WidgetSpec, span = 5): StoredLayout {
  const withSpec = { ...layout, custom: [...layout.custom.filter((c) => c.id !== spec.id), spec] };
  if (layout.widgets.some((w) => w.type === `custom:${spec.id}`)) return withSpec;
  return add(withSpec, `custom:${spec.id}`, span);
}

/** Keep stored layouts usable after widget types are renamed or removed. */
export function sanitize(layout: StoredLayout | null, known: ReadonlySet<string>): StoredLayout {
  if (!layout) return DEFAULT_LAYOUT;
  const customIds = new Set(layout.custom.map((c) => `custom:${c.id}`));
  const widgets = layout.widgets.filter(
    (w) => (known.has(w.type) || customIds.has(w.type)) && (SPANS as readonly number[]).includes(w.span),
  );
  return widgets.length ? { version: 1, widgets, custom: layout.custom } : DEFAULT_LAYOUT;
}

function newId(): string {
  return `w${Math.random().toString(36).slice(2, 9)}`;
}
