import { OwnerNeededBanner } from "./widgets/phoneCalls";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { SreSnapshot, TimeRange, WidgetSpec } from "../contracts";
import type { StoredLayout, VoiceContext } from "../adapters/ports";
import { useAdapters, useLog } from "../state/adapters";
import { AlertLayer, SoundToggle, useAlerts } from "./alerts";
import {
  useApprovalDecider,
  useConversation,
  useConversationList,
  useMivaActivity,
  usePhoneCalls,
  usePhoneControls,
  usePhoneEvents,
  useLayout,
  useNow,
  useSnapshot,
  useTriage,
  useVoice,
  useVoiceApprovals,
} from "../state/hooks";
import { countWord, hhmm, plural } from "../lib/format";
import { Logo, Plus, Power, Widgets } from "../ui/icons";
import { CustomizePanel } from "./CustomizePanel";
import { DEFAULT_LAYOUT, add, addCustom, move, remove, resize } from "./layout";
import { MivaDock } from "./MivaDock";
import { CloseReview } from "./CloseReview";
import { SummaryReview } from "./SummaryReview";
import { NotificationsBell, NotificationsPanel, type NotificationsTab } from "./NotificationsPanel";
import { VoiceApprovals } from "./VoiceApprovals";
import { WidgetFrame, type EditHandlers } from "./WidgetFrame";
import { CustomWidget } from "./widgets/CustomWidget";
import { KNOWN_TYPES, WIDGETS } from "./widgets/registry";
import type { WidgetCtx } from "./widgets/coreWidgets";

const RANGES: TimeRange[] = ["1h", "24h", "7d"];

/** What the SRE's MIVA is told about the screen: the dashboard's widgets (custom ones by title), its time range, and
 * the notifications panel when it is open. The backend's context engine inserts the live data those show. */
export function sreContext(layout: StoredLayout, range: TimeRange, panelOpen: boolean): VoiceContext {
  const widgets = layout.widgets
    .filter((w) => w.type !== "add")
    .map((w) => (w.type.startsWith("custom:") ? `custom:${layout.custom.find((c) => `custom:${c.id}` === w.type)?.title ?? "widget"}` : w.type))
    .map((w) => w.slice(0, 80));
  return { console: "sre", widgets: panelOpen ? [...widgets, "notices"] : widgets, range };
}

/** One-line finding for the top of the page, derived from the snapshot. */
export function headline(s: SreSnapshot): { title: string; sub: string } {
  const sev1 = s.incidents.filter((i) => i.severity === "SEV1" && i.status !== "closed");
  const bridges = s.bridges.length;
  const bridgesTxt = bridges ? `${countWord(bridges, true)} ${plural(bridges, "bridge")} live` : "no bridges open";
  const title = sev1.length
    ? `${countWord(sev1.length)} SEV1 on ${sev1.map((i) => i.channel).join(", ")}, ${bridgesTxt}`
    : s.kpis.open_incidents
      ? `${countWord(s.kpis.open_incidents)} open ${plural(s.kpis.open_incidents, "incident")}, no SEV1`
      : "All channels clean";
  const approvals = s.approvals.length;
  const sub = [
    bridges
      ? `MIVA is on ${bridges === 1 ? "the bridge" : bridges === 2 ? "both bridges" : `all ${countWord(bridges, true)} bridges`}.`
      : null,
    approvals
      ? `${countWord(approvals)} ${plural(approvals, "action is", "actions are")} waiting for approval.`
      : "Nothing is waiting for approval.",
  ]
    .filter(Boolean)
    .join(" ");
  return { title, sub };
}

export function SrePage() {
  const adapters = useAdapters();
  const [range, setRange] = useState<TimeRange>("24h");
  const [editing, setEditing] = useState(false);
  const [newIds, setNewIds] = useState<ReadonlySet<string>>(new Set());
  const { data, error, link } = useSnapshot(range);
  const now = useNow(1000);
  const [layout, update] = useLayout(KNOWN_TYPES);
  const [panel, setPanel] = useState<NotificationsTab | null>(null);
  const context = useMemo(() => sreContext(layout, range, panel !== null), [layout, range, panel]);
  const chat = useConversation("sre", context);
  const chats = useConversationList("sre", chat.info);
  const [closingId, setClosingId] = useState<string | null>(null);
  const voice = useVoice((t) => chat.addTurn(t));
  useEffect(() => adapters.voice.setContext(context), [adapters.voice, context]);
  const triage = useTriage();
  const closeChat = useCallback(async () => {
    setClosingId(chat.info?.conversation_id ?? null);
    try {
      await chat.close();
    } finally {
      setClosingId(null);
      void chats.refresh();
    }
  }, [chat, chats]);
  const voiceApprovals = useVoiceApprovals();
  const activity = useMivaActivity();
  const phone = usePhoneEvents();
  const calls = usePhoneCalls();
  const controls = usePhoneControls();

  const decide = useApprovalDecider(adapters.sre);
  const alerts = useAlerts();
  const log = useLog();
  const editedOnce = useRef(false);
  useEffect(() => {
    if (!editing && !editedOnce.current) return;
    editedOnce.current = true;
    log.info(editing ? "customize.opened" : "customize.closed");
  }, [editing, log]);

  const edit: EditHandlers = useMemo(
    () => ({
      onMove: (from, to) => {
        log.info("widget.moved", { widget: from, to });
        update((l) => move(l, from, to));
      },
      onStep: (id, dir) => {
        log.info("widget.moved", { widget: id, step: dir });
        update((l) => {
          const i = l.widgets.findIndex((w) => w.id === id);
          const j = i + dir;
          return j < 0 || j >= l.widgets.length ? l : move(l, id, l.widgets[j].id);
        });
      },
      onResize: (id, dir) => {
        log.info("widget.resized", { widget: id, step: dir });
        update((l) => resize(l, id, dir));
      },
      onRemove: (id) => {
        log.info("widget.removed", { widget: id });
        update((l) => remove(l, id));
      },
    }),
    [update, log],
  );

  const addSpec = useCallback(
    (spec: WidgetSpec) => {
      log.info("widget.custom_added", { spec_id: spec.id, viz: spec.viz });
      update((l) => addCustom(l, spec));
      setNewIds((s) => new Set([...s, `custom:${spec.id}`]));
    },
    [update, log],
  );
  const addedSpecIds = useMemo(
    () => new Set(layout.widgets.filter((w) => w.type.startsWith("custom:")).map((w) => w.type.slice(7))),
    [layout],
  );

  const chatsProps = {
    items: chats.items,
    error: chats.error,
    currentId: chat.info?.conversation_id ?? null,
    closingId,
    now,
    onOpen: (id: string) => void chat.open(id),
    onRename: chats.rename,
    onDelete: async (id: string) => {
      await chats.remove(id);
      chat.forget(id);
    },
  };
  const ctx: WidgetCtx | null = data ? { snap: data, now, decide, chats: chatsProps, activity, phone, calls, controls } : null;
  const head = data ? headline(data) : null;
  const sev1 = data?.incidents.find((i) => i.severity === "SEV1" && i.status !== "closed");
  const suggestions = [
    sev1 ? `Summarise ${sev1.id}` : "Summarise open incidents",
    sev1 ? `Who is on the ${sev1.channel.split(" ")[0]} bridge?` : "Who is on call?",
    "Add a widget: SEV2s by channel this week",
  ];

  return (
    <div className="app">
      <AlertLayer {...alerts} />
      <header className="topbar">
        <div className="topbar-inner">
          <a className="brand" href="#/sre">
            <Logo />
            <span className="brand-name">MIVA</span>
            <span className="brand-sub">SRE console</span>
          </a>
          <nav className="nav" aria-label="Consoles">
            <a className="on" href="#/sre" aria-current="page">
              Overview
            </a>
            <a href="#/operator">Operator console</a>
          </nav>
          <div className="topbar-right">
            {adapters.mode === "mock" && <span className="pill pill-quiet hide-sm">Sample data</span>}
            <span className={`pill pill-quiet link-${link}`} title="Connection to MIVA's backend">
              <span className="dot" aria-hidden /> {link === "live" ? "Live" : link === "connecting" ? "Connecting" : "Offline"}
            </span>
            {data && (
              <span className={`pill pill-quiet hide-sm ${data.kill_switch_armed ? "tone-ok" : "tone-bad"}`}>
                <Power /> Kill switch {data.kill_switch_armed ? "armed" : "engaged"}
              </span>
            )}
            <SoundToggle {...alerts} />
            <NotificationsBell notices={triage.data} open={panel !== null} onToggle={() => setPanel((p) => (p ? null : "notifications"))} />
            <button className={`btn ${editing ? "btn-primary" : ""}`} type="button" aria-pressed={editing} onClick={() => setEditing((e) => !e)}>
              <Widgets /> {editing ? "Done" : "Customize"}
            </button>
          </div>
        </div>
      </header>

      <div className={`body ${editing ? "body-editing" : ""}`}>
        <main className="main">
          <div className="title-row">
            <div className="title-block">
              <h1>{head?.title ?? "Loading the overview…"}</h1>
              {head && <p className="lede">{head.sub}</p>}
            </div>
            <div className="title-tools">
              {data && <span className="faint small">Updated {hhmm(data.generated_at)}</span>}
              <div className="seg" role="group" aria-label="Time range">
                {RANGES.map((r) => (
                  <button key={r} type="button" className={r === range ? "on" : ""} aria-pressed={r === range} onClick={() => {
                    setRange(r);
                    log.info("range.changed", { range: r });
                  }}>
                    {r}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {error && (
            <p className="error banner" role="alert">
              Could not load the overview: {error}
            </p>
          )}

          <OwnerNeededBanner calls={calls.calls} reply={calls.reply} />

          <VoiceApprovals cards={voiceApprovals.cards} now={now} onDecide={voiceApprovals.decide} />

          <CloseReview />

          <SummaryReview />

          {ctx && (
            <div className="grid">
              {layout.widgets.map((w) => {
                if (w.type === "add")
                  return editing ? null : (
                    <section key={w.id} className="add-tile" style={{ gridColumn: `span ${w.span}` }} aria-label="Add a widget">
                      <span className="add-icon">
                        <Plus />
                      </span>
                      <h2 className="widget-title">Add a widget</h2>
                      <p className="soft">Pick one from the library, or describe it to MIVA: "show SEV2s by channel this week".</p>
                      <button className="btn" type="button" onClick={() => setEditing(true)}>
                        Open the widget library
                      </button>
                    </section>
                  );
                if (w.type.startsWith("custom:")) {
                  const spec = layout.custom.find((c) => `custom:${c.id}` === w.type);
                  if (!spec) return null;
                  return (
                    <WidgetFrame key={w.id} id={w.id} span={w.span} title={spec.title} subtitle="built with MIVA" editing={editing} isNew={newIds.has(w.type)} edit={edit}>
                      <CustomWidget spec={spec} incidents={ctx.snap.incidents} now={now} />
                    </WidgetFrame>
                  );
                }
                const def = WIDGETS[w.type];
                if (!def) return null;
                return (
                  <WidgetFrame
                    key={w.id}
                    id={w.id}
                    span={w.span}
                    title={def.title(ctx)}
                    subtitle={def.subtitle?.(ctx)}
                    frameless={def.frameless}
                    editing={editing}
                    edit={edit}
                  >
                    {def.render(ctx)}
                  </WidgetFrame>
                );
              })}
            </div>
          )}
        </main>

        {editing && (
          <CustomizePanel
            layout={layout}
            onAdd={(type, span) => {
              log.info("widget.added", { type, span });
              update((l) => add(l, type, span));
            }}
            onAskMiva={(prompt) => void chat.send(prompt)}
            onReset={() => update(() => DEFAULT_LAYOUT)}
            onDone={() => setEditing(false)}
          />
        )}
      </div>

      {panel && (
        <NotificationsPanel
          now={now}
          tab={panel}
          onTab={setPanel}
          onClose={() => setPanel(null)}
          onAskMiva={(prompt) => {
            log.info("notifications.ask_miva");
            setPanel(null);
            void chat.send(prompt);
          }}
          triage={triage}
        />
      )}

      <MivaDock
        messages={chat.messages}
        busy={chat.busy}
        onSend={(t) => void chat.send(t)}
        onStop={chat.stop}
        onClear={() => void closeChat()}
        conversationTitle={chat.info?.title ?? null}
        closing={!!closingId}
        voiceState={voice.state}
        voiceDetail={voice.detail}
        voiceActive={voice.active}
        onTalk={() => void voice.toggle()}
        suggestions={suggestions}
        incidents={data?.incidents ?? []}
        now={now}
        addedSpecIds={addedSpecIds}
        onAddWidget={addSpec}
      />
    </div>
  );
}
