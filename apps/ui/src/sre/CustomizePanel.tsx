import type { StoredLayout } from "../adapters/ports";
import { Plus } from "../ui/icons";
import { WIDGETS } from "./widgets/registry";

interface Props {
  layout: StoredLayout;
  onAdd: (type: string, span: number) => void;
  onAskMiva: (prompt: string) => void;
  onReset: () => void;
  onDone: () => void;
}

const IDEAS = ["Show SEV2s by channel this week", "Table of open incidents by owner", "How many SEV1s in the last 24 h"];

/** Side panel in customize mode: the widget library and a way to have MIVA draft a new one. */
export function CustomizePanel({ layout, onAdd, onAskMiva, onReset, onDone }: Props) {
  const placed = new Set(layout.widgets.map((w) => w.type));
  return (
    <aside className="customize" aria-label="Customize the dashboard">
      <div className="customize-head">
        <h2 className="widget-title">Customize</h2>
        <button className="btn btn-primary push" type="button" onClick={onDone}>
          Done
        </button>
      </div>
      <p className="muted small">
        Drag a widget to move it, or use its arrows. Changes are saved in this browser.
      </p>

      <section className="stack-sm" aria-label="Build with MIVA">
        <h3 className="panel-h">Build with MIVA</h3>
        <p className="soft small">Describe a widget in the chat below. MIVA drafts it from the incident data; you add it if it looks right.</p>
        {IDEAS.map((idea) => (
          <button key={idea} className="chip chip-block" type="button" onClick={() => onAskMiva(idea)}>
            {idea}
          </button>
        ))}
      </section>

      <section className="stack-sm" aria-label="Widget library">
        <h3 className="panel-h">Widget library</h3>
        {Object.entries(WIDGETS).map(([type, def]) => (
          <div className="lib" key={type}>
            <span className="lib-text">
              <span className="lib-name">{def.name}</span>
              <span className="muted small">{def.description}</span>
            </span>
            <button
              className="btn btn-sm"
              type="button"
              disabled={placed.has(type)}
              onClick={() => onAdd(type, def.defaultSpan)}
              aria-label={`Add ${def.name}`}
            >
              {placed.has(type) ? "Added" : <><Plus size={14} /> Add</>}
            </button>
          </div>
        ))}
        {!placed.has("add") && (
          <button className="link-btn" type="button" onClick={() => onAdd("add", 3)}>
            Bring back the "Add a widget" tile
          </button>
        )}
      </section>

      <button className="link-btn" type="button" onClick={onReset}>
        Reset to the default layout
      </button>
    </aside>
  );
}
