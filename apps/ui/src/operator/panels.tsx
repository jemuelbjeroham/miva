/** Operator side panels: source list, alarms, approvals, bridge, and the shared top bar. */
import { useState } from "react";
import type { Bridge, PendingApproval, Seat, SourceState, MultiviewerLink } from "../contracts";
import type { LinkStatus } from "../adapters/ports";
import { clockDuration, compactSeconds, countdown, initials } from "../lib/format";
import { Logo, Power } from "../ui/icons";
import { RISK_LABEL, ROLE_LABEL } from "../sre/widgets/labels";
import { activeAlarms, groupSources, sourceLabel } from "./wall";

const pad = (n: number) => String(n).padStart(2, "0");

export function OperatorTopBar(p: {
  now: number;
  seat: Seat | null;
  multiviewer: MultiviewerLink | null;
  layoutName: string | null;
  sourcesLink: LinkStatus;
  killSwitchArmed: boolean | null;
  mock: boolean;
  children?: React.ReactNode;
}) {
  const d = new Date(p.now);
  const synced = p.multiviewer ? compactSeconds((p.now - Date.parse(p.multiviewer.synced_at)) / 1000) : null;
  const mvOk = p.multiviewer?.status === "live" && p.sourcesLink === "live";
  return (
    <header className="topbar">
      <div className="topbar-inner op-topbar">
        <a className="brand" href="#/operator">
          <Logo />
          <span className="brand-name">MIVA</span>
          <span className="brand-sub">Operator console</span>
        </a>
        <nav className="nav" aria-label="Consoles">
          <a href="#/sre">SRE overview</a>
          <a className="on" href="#/operator" aria-current="page">
            Operator console
          </a>
        </nav>
        {p.children}
        {p.multiviewer && (
          <span className={`pill pill-quiet hide-sm ${mvOk ? "" : "tone-warn"}`} title="Where the wall and its alarms come from">
            <span className={`dot ${mvOk ? "tone-ok" : "tone-warn"}`} aria-hidden /> Multiviewer {p.multiviewer.name}
            {p.layoutName ? ` · ${p.layoutName}` : ""} · {mvOk ? `synced ${synced} ago` : p.sourcesLink === "live" ? p.multiviewer.status : "feed offline"}
          </span>
        )}
        <div className="topbar-right">
          {p.mock && <span className="pill pill-quiet hide-sm">Sample data</span>}
          {p.seat && (
            <span className="pill pill-quiet hide-sm">
              {p.seat.room} · {p.seat.desk}
            </span>
          )}
          {p.killSwitchArmed !== null && (
            <span className={`pill pill-quiet hide-sm ${p.killSwitchArmed ? "tone-ok" : "tone-bad"}`}>
              <Power /> Kill switch {p.killSwitchArmed ? "armed" : "engaged"}
            </span>
          )}
          <span className="mono clock" aria-label="Time">
            {pad(d.getHours())}:{pad(d.getMinutes())}:{pad(d.getSeconds())}
          </span>
          {p.seat && (
            <span className="seat-avatar" title={`${p.seat.display_name}${p.seat.role ? ` · ${ROLE_LABEL[p.seat.role]?.replace(/^an? /, "") ?? p.seat.role}` : ""}`}>
              {initials(p.seat.display_name)}
            </span>
          )}
        </div>
      </div>
    </header>
  );
}

export function SourceList(p: { sources: SourceState[]; selected: string | null; onSelect: (id: string) => void; onWall: ReadonlySet<string> }) {
  const [filter, setFilter] = useState("");
  const [only, setOnly] = useState<"all" | "alarms" | "wall">("all");
  const pick = (s: SourceState) => only === "all" || (only === "alarms" ? s.alarms.length > 0 : p.onWall.has(s.id));
  const groups = groupSources(p.sources.filter(pick), filter);
  const count = (f: (s: SourceState) => boolean) => p.sources.filter(f).length;
  const filters: [typeof only, string][] = [
    ["all", `All ${p.sources.length}`],
    ["alarms", `Alarms ${count((s) => s.alarms.length > 0)}`],
    ["wall", `On wall ${count((s) => p.onWall.has(s.id))}`],
  ];
  return (
    <aside className="panel sources" aria-label="Sources">
      <div className="panel-title">
        <h2 className="widget-title">Sources</h2>
        <span className="muted small">from the multiviewer</span>
      </div>
      <label htmlFor="src-filter" className="sr-only">
        Filter sources
      </label>
      <input id="src-filter" className="field" type="search" placeholder="Filter: CH-04, Sports, B…" value={filter} onChange={(e) => setFilter(e.target.value)} />
      <div className="filters" role="group" aria-label="Show">
        {filters.map(([key, label]) => (
          <button key={key} type="button" className={`filter ${only === key ? "on" : ""} ${key === "alarms" ? "filter-alarm" : ""}`} aria-pressed={only === key} onClick={() => setOnly(key)}>
            {label}
          </button>
        ))}
      </div>
      <div className="source-groups">
        {groups.map((g) =>
          g.items.length ? (
            <div key={g.name}>
              <div className="group-head">
                <span>{g.name}</span>
                <span className="faint">{g.total}</span>
              </div>
              {g.items.map((s) => {
                const a = s.alarms[0];
                return (
                  <button key={s.id} type="button" className={`src ${p.selected === s.id ? "src-on" : ""}`} aria-pressed={p.selected === s.id} onClick={() => p.onSelect(s.id)}>
                    <span className={`shape shape-${s.status === "critical" ? "bad" : s.status === "warning" ? "warn" : s.status === "ok" ? "ok" : "idle"}`} aria-hidden />
                    <span className="src-text">
                      <span>
                        <span className="mono id">{s.channel ?? s.id}</span> {s.name}
                        {s.side ? ` ${s.side}` : ""}
                        {s.on_air && <span className="src-air">PGM</span>}
                      </span>
                      <span className={`small ${a ? (a.severity === "critical" ? "tone-bad" : "tone-warn") : "faint"}`}>
                        {a ? `${a.value ? `${a.kind === "lipsync" ? "Lip-sync" : a.kind === "loudness" ? "Loudness" : ""} ${a.value}`.trim() : alarmTitle(a.kind)}${a.miva_note ? " · MIVA on it" : ""}` : s.status === "idle" ? "Not on air" : "Clean"}
                      </span>
                    </span>
                  </button>
                );
              })}
            </div>
          ) : null,
        )}
        {!groups.some((g) => g.items.length) && <p className="empty small">No sources match.</p>}
      </div>
    </aside>
  );
}

function alarmTitle(kind: string): string {
  return { black: "Black", freeze: "Frozen", silence: "Silent", subtitles: "No subtitles", no_signal: "No signal" }[kind] ?? kind;
}

export function AlarmsPanel(p: { sources: SourceState[]; now: number; onSelect: (id: string) => void }) {
  const alarms = activeAlarms(p.sources);
  return (
    <section className="panel" aria-label="Alarms now">
      <div className="panel-title">
        <h2 className="widget-title">Alarms now</h2>
        <span className="muted small">{alarms.length}</span>
      </div>
      {!alarms.length && <p className="empty small">No alarms.</p>}
      <ul className="alarm-list">
        {alarms.map(({ source, alarm }) => (
          <li key={`${source.id}-${alarm.kind}`}>
            <button type="button" className="alarm-row" onClick={() => p.onSelect(source.id)}>
              <span className={`shape shape-${alarm.severity === "critical" ? "bad" : "warn"}`} aria-hidden />
              <span className="alarm-text">
                <span className="alarm-title">
                  {sourceLabel(source)} · {alarm.kind === "lipsync" ? "lip-sync" : alarm.kind.replace("_", " ")}
                  {alarm.value ? ` ${alarm.value}` : ""}
                </span>
                <span className="muted small">{alarm.miva_note ? `MIVA: ${alarm.miva_note}` : "MIVA has not picked this up yet"}</span>
              </span>
              <span className="mono faint small">{compactSeconds((p.now - Date.parse(alarm.since)) / 1000)}</span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

/**
 * A pending action for this desk. Whether the desk may approve is shown from the seat's role as a hint only:
 * the MCP policy engine decides, using the approver identity from the session.
 */
export function ApprovalCard(p: { approval: PendingApproval; seat: Seat | null; now: number; onDecide: (token: string, approved: boolean) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const a = p.approval;
  const left = countdown(a.expires_at, p.now);
  const risk = RISK_LABEL[a.risk_tier];
  const roles = a.approver_roles.map((r) => ROLE_LABEL[r] ?? r.replace(/_/g, " ")).join(" or ");
  const canHere = !!p.seat?.role && a.approver_roles.includes(p.seat.role);
  const act = async (approved: boolean) => {
    setBusy(true);
    setError(null);
    try {
      await p.onDecide(a.token, approved);
    } catch (e) {
      setError((e as Error).message || "The decision did not go through.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="panel approval-panel" aria-label="Waiting for your approval">
      <div className="panel-title">
        <h2 className="widget-title">Waiting for {canHere ? "your " : ""}approval</h2>
        <span className={`mono small push ${left ? "tone-warn" : "faint"}`}>{left ?? "expired"}</span>
      </div>
      <span className="approval-title big">{a.readback}</span>
      <span className="muted small">
        Proposed by {a.request.requested_by} for {a.request.incident_id}
      </span>
      <span className={`pill ${risk.cls}`} style={{ alignSelf: "flex-start" }}>
        {risk.label} · needs {roles}
      </span>
      <div className="actions">
        <button className="btn btn-primary" type="button" disabled={!left || busy || !canHere} onClick={() => act(true)}>
          Approve
        </button>
        <button className="btn" type="button" disabled={!left || busy} onClick={() => act(false)}>
          Reject
        </button>
      </div>
      <span className="faint small">{canHere ? "You can also say “MIVA, approve” at this desk." : `This desk can't approve it: it needs ${roles}.`}</span>
      {error && (
        <p className="error small" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

export function BridgeCard({ bridge, now }: { bridge: Bridge; now: number }) {
  const people = bridge.participants.filter((x) => !x.is_miva).map((x) => x.display_name.split(" ")[0]);
  return (
    <section className="panel" aria-label="SRE bridge">
      <div className="panel-title">
        <span className="live" aria-hidden />
        <h2 className="widget-title">SRE bridge live</h2>
        <span className="mono muted small push">{clockDuration(bridge.started_at, now)}</span>
      </div>
      <span className="muted small">
        {bridge.incident_id} · {people.join(", ")} + MIVA
      </span>
      <a className="btn" href={bridge.meet_url} target="_blank" rel="noreferrer" style={{ alignSelf: "flex-start" }}>
        Join the bridge
      </a>
    </section>
  );
}
