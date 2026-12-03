import { useCallback, useEffect, useMemo, useState } from "react";
import type { ConsoleAlarm, SourceState } from "../contracts";
import type { VoiceContext } from "../adapters/ports";
import { useAdapters, useLog } from "../state/adapters";
import {
  useApprovalDecider,
  useConversation,
  useConversationList,
  useNow,
  useOperatorSnapshot,
  useSources,
  useTicketForm,
  useVoice,
} from "../state/hooks";
import { ConversationsPanel } from "../chat/ConversationsPanel";
import { MivaDock } from "../sre/MivaDock";
import { AlarmsPanel, ApprovalCard, BridgeCard, OperatorTopBar, SourceList } from "./panels";
import { SourceTile } from "./SourceTile";
import { TicketCard } from "./TicketCard";
import { arrangeTiles, sourceLabel, wallHeadline, type WallView } from "./wall";

const MAX_VOICE_ALARMS = 20;

/** What MIVA is told when the operator talks: the wall's channels and the alarms on screen (selected first). */
export function voiceContext(selected: string | null, sources: SourceState[], onWall: Set<string>): VoiceContext {
  const shown = onWall.size ? sources.filter((s) => onWall.has(s.id)) : sources;
  const channels = [...new Set(shown.map((s) => s.channel).filter((c): c is string => !!c))];
  const rank = (s: SourceState) => (s.id === selected ? 0 : s.status === "critical" ? 1 : 2);
  const alarms: ConsoleAlarm[] = [...shown]
    .sort((a, b) => rank(a) - rank(b))
    .flatMap((s) =>
      s.alarms.map((a) => ({ source_id: s.id, channel: s.channel, side: s.side, kind: a.kind, severity: a.severity, since: a.since, value: a.value, on_air: s.on_air })),
    )
    .slice(0, MAX_VOICE_ALARMS);
  return { console: "operator", ...(selected ? { source_id: selected } : {}), channels, alarms };
}

const VIEWS: [WallView, string][] = [
  ["wall", "Wall"],
  ["grid", "Grid"],
  ["alarms", "Alarms only"],
];

/** The multiview wall: every source from the multiviewer, alarms, approvals, and MIVA at the bottom. */
/** `readOnly`: an SRE looking at the operator console: the wall and details, no MIVA talk / chat, tickets or
 * approvals (the backend refuses those for their role anyway). */
export function OperatorPage({ initialSelected = null, readOnly = false }: { initialSelected?: string | null; readOnly?: boolean }) {
  const adapters = useAdapters();
  const now = useNow(1000);
  const [layoutId, setLayoutId] = useState<string | null>(null);
  const [view, setView] = useState<WallView>("wall");
  const [selected, setSelectedRaw] = useState<string | null>(initialSelected);
  const log = useLog();
  const setSelected = useCallback(
    (id: string | null) => {
      setSelectedRaw(id);
      log.info(id ? "wall.select" : "wall.deselect", { source_id: id ?? undefined });
    },
    [log],
  );
  const changeView = (v: WallView) => {
    setView(v);
    log.info("wall.view", { view: v });
  };
  const changeLayout = (id: string) => {
    setLayoutId(id);
    log.info("wall.layout", { layout_id: id });
  };
  const snap = useOperatorSnapshot(layoutId);
  const { sources, byId, link: sourcesLink, error: sourcesError } = useSources();

  const layout = snap.data?.layout ?? null;
  const onWall = useMemo(() => new Set(layout?.cells.map((c) => c.source_id) ?? []), [layout]);
  const voiceCtx = useMemo(() => voiceContext(selected, sources, onWall), [selected, sources, onWall]);
  const voiceKey = JSON.stringify([voiceCtx.source_id, voiceCtx.channels, voiceCtx.alarms?.map((a) => [a.source_id, a.kind, a.severity, a.on_air])]);
  // what is on screen (selection, channels, alarms), not every meter tick: the same context for voice and chat
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const screen = useMemo(() => voiceCtx, [voiceKey]);
  useEffect(() => adapters.voice.setContext(screen), [adapters.voice, screen]);
  const chat = useConversation("operator", screen);
  const chats = useConversationList("operator", chat.info);
  const [closingId, setClosingId] = useState<string | null>(null);
  const closeChat = async () => {
    setClosingId(chat.info?.conversation_id ?? null);
    try {
      await chat.close();
    } finally {
      setClosingId(null);
      void chats.refresh();
    }
  };
  const voice = useVoice((t) => chat.addTurn(t));
  const ticket = useTicketForm();
  const { columns, tiles } = arrangeTiles(view, layout, byId, sources);
  const head = sources.length ? wallHeadline(sources, onWall) : null;
  const sel = selected ? byId.get(selected) : undefined;
  const decide = useApprovalDecider(adapters.operator);

  const suggestions = sel
    ? sel.alarms.length
      ? [`What's wrong with ${sel.channel ?? sel.id}?`, ...(sel.side ? ["Compare A and B"] : []), "What is MIVA doing about it?"]
      : [`Is ${sel.channel ?? sel.id} clean?`, "Who owns this source?"]
    : ["What needs attention?", "Which channels are on B?", "Any black or silence right now?"];

  return (
    <div className="app op">
      <OperatorTopBar
        now={now}
        seat={snap.data?.seat ?? null}
        multiviewer={snap.data?.multiviewer ?? null}
        layoutName={layout?.name ?? null}
        sourcesLink={sourcesLink}
        killSwitchArmed={snap.data?.kill_switch_armed ?? null}
        mock={adapters.mode === "mock"}
      />

      <div className="op-body">
        <SourceList sources={sources} selected={selected} onSelect={setSelected} onWall={onWall} />

        <main className="op-main">
          <div className="title-row">
            <div className="title-block">
              <h1>{head?.title ?? "Connecting to the multiviewer…"}</h1>
              {head && <p className="lede">{head.sub}</p>}
            </div>
            <div className="title-tools">
              {snap.data && snap.data.layouts.length > 1 && (
                <>
                  <label htmlFor="layout-pick" className="sr-only">
                    Wall layout
                  </label>
                  <select id="layout-pick" className="field field-select" value={layout?.id ?? ""} onChange={(e) => changeLayout(e.target.value)}>
                    {snap.data.layouts.map((l) => (
                      <option key={l.id} value={l.id}>
                        {l.name}
                      </option>
                    ))}
                  </select>
                </>
              )}
              <div className="seg" role="group" aria-label="Wall view">
                {VIEWS.map(([v, label]) => (
                  <button key={v} type="button" className={v === view ? "on" : ""} aria-pressed={v === view} onClick={() => changeView(v)}>
                    {label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {(snap.error || sourcesError) && (
            <p className="error banner" role="alert">
              {sourcesError ? `Sources unavailable: ${sourcesError}` : `Console data unavailable: ${snap.error}`}
            </p>
          )}

          <section className="wall" aria-label="Multiview wall" style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}>
            {tiles.map((t) => (
              <SourceTile
                key={`${t.source.id}-${t.col}-${t.row}`}
                source={t.source}
                now={now}
                big={t.w > 1 || t.h > 1}
                selected={selected === t.source.id}
                onSelect={(id) => setSelected(selected === id ? null : id)}
                style={{ gridColumn: `${t.col} / span ${t.w}`, gridRow: `${t.row} / span ${t.h}`, aspectRatio: `${16 * t.w} / ${9 * t.h}` }}
              />
            ))}
            {!tiles.length && <p className="empty wall-empty">{view === "alarms" ? "No alarms." : "No tiles yet."}</p>}
          </section>
          <p className="faint small">
            Tiles mirror the multiviewer layout and its alarms. Select a tile to hear it.
            {sel && (
              <>
                {" "}
                <a href={`#/operator/source/${encodeURIComponent(sel.id)}`}>Open {sourceLabel(sel)} details</a>
              </>
            )}
          </p>
        </main>

        <aside className="op-rail">
          {ticket.form && !readOnly && (
            <TicketCard form={ticket.form} outcome={ticket.outcome} onConfirm={ticket.confirm} onEdit={ticket.edit} onDismiss={ticket.dismiss} />
          )}
          <AlarmsPanel sources={sources} now={now} onSelect={setSelected} />
          {!readOnly && snap.data?.approvals.map((a) => <ApprovalCard key={a.token} approval={a} seat={snap.data!.seat} now={now} onDecide={decide} />)}
          {snap.data?.bridges.map((b) => <BridgeCard key={b.incident_id} bridge={b} now={now} />)}
          <div className="panel">
            <ConversationsPanel
              items={chats.items}
              error={chats.error}
              currentId={chat.info?.conversation_id ?? null}
              closingId={closingId}
              now={now}
              limit={6}
              onOpen={(id) => void chat.open(id)}
              onRename={chats.rename}
              onDelete={async (id) => {
                await chats.remove(id);
                chat.forget(id);
              }}
            />
          </div>
        </aside>
      </div>

      {readOnly ? (
        <p className="readonly-note" role="note">
          Read-only: your role can watch the operator console. Use the SRE console to act.
        </p>
      ) : (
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
        placeholder={sel ? `Ask MIVA about ${sourceLabel(sel)}` : "Ask MIVA about the wall"}
        context={sel ? { label: sourceLabel(sel), href: `#/operator/source/${encodeURIComponent(sel.id)}`, onClear: () => setSelected(null) } : null}
      />
      )}
    </div>
  );
}
