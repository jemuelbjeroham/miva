import { Component, useState, type DragEvent, type ErrorInfo, type ReactNode } from "react";
import { ArrowLeft, ArrowRight, Close, Grip, Narrower, Wider } from "../ui/icons";

export interface EditHandlers {
  onMove: (fromId: string, toId: string) => void;
  onStep: (id: string, dir: 1 | -1) => void; // move earlier / later
  onResize: (id: string, dir: 1 | -1) => void;
  onRemove: (id: string) => void;
}

interface Props {
  id: string;
  span: number;
  title: string;
  subtitle?: string | null;
  frameless?: boolean;
  editing: boolean;
  isNew?: boolean;
  edit: EditHandlers;
  children: ReactNode;
}

const DRAG_MIME = "application/x-miva-widget";

/** One widget's failure stays in that widget: the rest of the console keeps working (and it can try again). */
export class WidgetGuard extends Component<{ title: string; children: ReactNode }, { error: string | null }> {
  state = { error: null as string | null };
  static getDerivedStateFromError(e: unknown) {
    return { error: e instanceof Error ? e.message : String(e) };
  }
  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error(`widget "${this.props.title}" failed`, error, info.componentStack);
  }
  render() {
    if (this.state.error === null) return this.props.children;
    return (
      <p className="error small" role="alert">
        This widget hit an error ({this.state.error}).{" "}
        <button className="link-btn" type="button" onClick={() => this.setState({ error: null })}>
          Try again
        </button>
      </p>
    );
  }
}

/** A floating card on the 12-column grid. In customize mode it can be dragged, resized and removed. */
export function WidgetFrame({ id, span, title, subtitle, frameless, editing, isNew, edit, children }: Props) {
  const [over, setOver] = useState(false);
  const dragProps = editing
    ? {
        draggable: true,
        onDragStart: (e: DragEvent) => {
          e.dataTransfer.setData(DRAG_MIME, id);
          e.dataTransfer.effectAllowed = "move";
        },
        onDragOver: (e: DragEvent) => {
          if (e.dataTransfer.types.includes(DRAG_MIME)) {
            e.preventDefault();
            setOver(true);
          }
        },
        onDragLeave: () => setOver(false),
        onDrop: (e: DragEvent) => {
          e.preventDefault();
          setOver(false);
          const from = e.dataTransfer.getData(DRAG_MIME);
          if (from && from !== id) edit.onMove(from, id);
        },
      }
    : {};

  const cls = [
    "widget",
    frameless && !editing ? "widget-bare" : "",
    editing ? "widget-edit" : "",
    over ? "widget-over" : "",
    isNew ? "widget-new" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <section className={cls} style={{ gridColumn: `span ${span}` }} aria-label={title} {...dragProps}>
      {(!frameless || editing) && (
        <header className="widget-head">
          <span className="grip" aria-hidden>
            <Grip />
          </span>
          <h2 className="widget-title">{title}</h2>
          {subtitle && <span className="widget-sub">{subtitle}</span>}
          {editing && (
            <span className="edit-tools">
              <button className="icon-btn" type="button" aria-label={`Move ${title} earlier`} onClick={() => edit.onStep(id, -1)}>
                <ArrowLeft />
              </button>
              <button className="icon-btn" type="button" aria-label={`Move ${title} later`} onClick={() => edit.onStep(id, 1)}>
                <ArrowRight />
              </button>
              <button className="icon-btn" type="button" aria-label={`Make ${title} narrower`} onClick={() => edit.onResize(id, -1)}>
                <Narrower />
              </button>
              <button className="icon-btn" type="button" aria-label={`Make ${title} wider`} onClick={() => edit.onResize(id, 1)}>
                <Wider />
              </button>
              <button className="icon-btn" type="button" aria-label={`Remove ${title}`} onClick={() => edit.onRemove(id)}>
                <Close />
              </button>
            </span>
          )}
        </header>
      )}
      <div className={editing ? "widget-body dim" : "widget-body"}>
        <WidgetGuard title={title}>{children}</WidgetGuard>
      </div>
    </section>
  );
}
