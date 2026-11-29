import type { MetricSeries } from "../contracts";
import { hhmm } from "../lib/format";

const TOLERANCE_MS = 45; // audio-late lip-sync limit used as the green band

/** Lip-sync offset over time for a source and its pair. HTML labels, SVG lines (scales to any width). */
export function OffsetChart({ series, labels }: { series: MetricSeries[]; labels: Record<string, string> }) {
  const all = series.flatMap((s) => s.points);
  if (!all.length) return <p className="empty small">No lip-sync readings for this source.</p>;
  const t0 = Math.min(...all.map((p) => Date.parse(p[0])));
  const t1 = Math.max(...all.map((p) => Date.parse(p[0])));
  const top = Math.max(200, Math.ceil(Math.max(...all.map((p) => p[1])) / 100) * 100);
  const lowest = Math.min(...all.map((p) => p[1]));
  const bottom = lowest < -20 ? Math.floor(lowest / 50) * 50 : 0; // small wobble around 0 stays on the axis
  const x = (ts: string) => ((Date.parse(ts) - t0) / Math.max(1, t1 - t0)) * 300;
  const y = (v: number) => 200 - ((v - bottom) / (top - bottom)) * 200;
  const tones = ["var(--bad)", "var(--ok)"];
  const latest = series.map((s) => s.points[s.points.length - 1]?.[1] ?? 0);
  // tone by state, not by position: an out-of-tolerance series is coral, an in-sync one is mint
  const toneOf = (i: number) => (latest[i] > TOLERANCE_MS ? tones[0] : tones[1]);
  const jump = series.map((s) => s.points.find((p, i) => i > 0 && Math.abs(p[1] - s.points[i - 1][1]) > TOLERANCE_MS)?.[0]).find(Boolean);
  const ticks = [t0, t0 + (t1 - t0) / 3, t0 + ((t1 - t0) * 2) / 3].map((t) => hhmm(new Date(t).toISOString()));

  return (
    <div className="chart">
      <div className="chart-axis" aria-hidden>
        <span>{top} ms</span>
        <span>{(top + bottom) / 2}</span>
        <span>{bottom}</span>
      </div>
      <div className="chart-plot">
        <div className="chart-band" style={{ bottom: `${((0 - bottom) / (top - bottom)) * 100}%`, height: `${(TOLERANCE_MS / (top - bottom)) * 100}%` }} />
        <span className="chart-band-label" style={{ bottom: `${((TOLERANCE_MS - bottom) / (top - bottom)) * 100}%` }}>
          tolerance +{TOLERANCE_MS} ms
        </span>
        {jump && <span className="chart-mark" style={{ left: `${(x(jump) / 300) * 100}%` }} />}
        <svg viewBox="0 0 300 200" preserveAspectRatio="none" role="img" aria-label={series.map((s, i) => `${labels[s.source_id] ?? s.source_id}: now ${latest[i]} ms`).join("; ")}>
          {series.map((s, i) => (
            <polyline
              key={s.source_id}
              points={s.points.map((p) => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(" ")}
              fill="none"
              stroke={toneOf(i)}
              strokeWidth={i === 0 ? 2.5 : 2}
              strokeDasharray={i === 0 ? undefined : "5 4"}
              vectorEffect="non-scaling-stroke"
              strokeLinejoin="round"
            />
          ))}
        </svg>
        {series.map((s, i) => (
          <span key={s.source_id} className="chart-label" style={{ top: `${Math.min(88, Math.max(2, (y(latest[i]) / 200) * 100 - 12))}%`, color: toneOf(i) }}>
            {labels[s.source_id] ?? s.source_id} · {latest[i] > 0 ? "+" : ""}
            {latest[i]} ms
          </span>
        ))}
      </div>
      <span />
      <div className="chart-ticks">
        {ticks.map((t, i) => (
          <span key={i}>{i === 1 && jump ? `${hhmm(jump)} jump` : t}</span>
        ))}
        <span>now</span>
      </div>
    </div>
  );
}
