import { useCallback, useEffect, useMemo, useState } from "react";
import type { ChatContext } from "../contracts";
import { useAdapters, useLog } from "../state/adapters";
import { useApprovalDecider, useChat, useNow, useOperatorSnapshot, useSources, useVoice } from "../state/hooks";
import { MivaDock } from "../sre/MivaDock";
import { AlarmsPanel, ApprovalCard, BridgeCard, OperatorTopBar, SourceList } from "./panels";
import { SourceTile } from "./SourceTile";
import { arrangeTiles, sourceLabel, wallHeadline, type WallView } from "./wall";

const VIEWS: [WallView, string][] = [
  ["wall", "Wall"],
  ["grid", "Grid"],
  ["alarms", "Alarms only"],
];

/** The multiview wall: every source from the multiviewer, alarms, approvals, and MIVA at the bottom. */
export function OperatorPage({ initialSelected = null }: { initialSelected?: string | null }) {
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

  const context: ChatContext = useMemo(() => ({ console: "operator", ...(selected ? { source_id: selected } : {}) }), [selected]);
  const chat = useChat(adapters.operatorChat, context);
  const voice = useVoice((t) => chat.addTurn(t));
  useEffect(() => {
    adapters.voice.setContext(context);
  }, [adapters.voice, context]);

  const layout = snap.data?.layout ?? null;
  const onWall = useMemo(() => new Set(layout?.cells.map((c) => c.source_id) ?? []), [layout]);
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
            Tiles mirror the multiviewer layout and its alarms. Pictures are low-rate thumbnails.
            {sel && (
              <>
                {" "}
                <a href={`#/operator/source/${encodeURIComponent(sel.id)}`}>Open {sourceLabel(sel)} details</a>
              </>
            )}
          </p>
        </main>

        <aside className="op-rail">
          <AlarmsPanel sources={sources} now={now} onSelect={setSelected} />
          {snap.data?.approvals.map((a) => <ApprovalCard key={a.token} approval={a} seat={snap.data!.seat} now={now} onDecide={decide} />)}
          {snap.data?.bridges.map((b) => <BridgeCard key={b.incident_id} bridge={b} now={now} />)}
        </aside>
      </div>

      <MivaDock
        messages={chat.messages}
        busy={chat.busy}
        onSend={(t) => void chat.send(t)}
        onStop={chat.stop}
        onClear={chat.clear}
        voiceState={voice.state}
        voiceDetail={voice.detail}
        voiceActive={voice.active}
        onTalk={() => void voice.toggle()}
        suggestions={suggestions}
        placeholder={sel ? `Ask MIVA about ${sourceLabel(sel)}` : "Ask MIVA about the wall"}
        context={sel ? { label: sourceLabel(sel), href: `#/operator/source/${encodeURIComponent(sel.id)}`, onClear: () => setSelected(null) } : null}
      />
    </div>
  );
}
