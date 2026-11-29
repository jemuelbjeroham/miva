import type { IncidentRow, WidgetSpec } from "../../contracts";
import { runSpec } from "./customQuery";

const BAR_TONE: Record<string, string> = { SEV1: "var(--bad)", SEV2: "var(--warn)", SEV3: "var(--info)", SEV4: "var(--info)" };

/** Renders a MIVA-drafted spec with the console's own charts. */
export function CustomWidget({ spec, incidents, now }: { spec: WidgetSpec; incidents: IncidentRow[]; now: number }) {
  const { rows, total } = runSpec(spec, incidents, now);
  if (spec.viz === "stat")
    return (
      <div className="stat">
        <span className="kpi-value">{total}</span>
        <span className="muted small">matching incidents</span>
      </div>
    );
  if (!rows.length) return <p className="empty">Nothing matches yet.</p>;
  if (spec.viz === "table")
    return (
      <div className="scroll">
        <table className="tbl">
          <thead>
            <tr>
              <th>{spec.group_by[0].toUpperCase() + spec.group_by.slice(1)}</th>
              <th className="num">Incidents</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.label}>
                <td>{r.label}</td>
                <td className="num mono">{r.count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  const max = rows[0].count;
  const single = spec.filter.severity?.length === 1 ? spec.filter.severity[0] : null;
  const tone = single ? BAR_TONE[single] : "var(--accent)";
  return (
    <div className="hbars">
      {rows.slice(0, 8).map((r) => (
        <div className="hbar" key={r.label}>
          <span className="hbar-label">{r.label}</span>
          <span className="hbar-track">
            <span className="hbar-fill" style={{ width: `${(r.count / max) * 100}%`, background: tone }} />
          </span>
          <span className="hbar-value mono">{r.count}</span>
        </div>
      ))}
    </div>
  );
}
