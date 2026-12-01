import type { SourceState } from "../contracts";
import { LiveVideo } from "./LiveVideo";
import { alarmBadge, meterPct, meterTone, sourceLabel } from "./wall";

interface Props {
  source: SourceState;
  now: number;
  selected?: boolean;
  big?: boolean;
  onSelect?: (id: string) => void;
  style?: React.CSSProperties;
}

/** One multiviewer tile: live picture (or a still), label (UMD), tally, alarm, timecode and audio meters. */
export function SourceTile({ source: s, now, selected, big, onSelect, style }: Props) {
  const alarm = s.alarms[0];
  const audio = s.metrics.audio_dbfs;
  const cls = [
    "tile",
    big ? "tile-big" : "",
    alarm ? `tile-${alarm.severity}` : "",
    selected ? "tile-selected" : "",
    s.status === "idle" ? "tile-idle" : "",
  ]
    .filter(Boolean)
    .join(" ");
  const label = `${sourceLabel(s)}${s.on_air ? ", on air" : ""}${alarm ? `, alarm: ${alarmBadge(alarm, now)}` : ""}`;
  return (
    <button type="button" className={cls} style={style} aria-label={label} aria-pressed={!!selected} onClick={() => onSelect?.(s.id)}>
      {s.stream_url && s.status !== "idle" ? (
        <LiveVideo src={s.stream_url} audible={!!selected} />
      ) : s.thumbnail_url ? (
        <img className="tile-img" src={s.thumbnail_url} alt="" draggable={false} />
      ) : (
        <span className="tile-img tile-noimg" />
      )}
      <span className="umd">
        <span className="mono">{s.channel ?? s.id}</span>
        <span className="umd-name">{s.name}</span>
        {s.side && <span className="tag">{s.side}</span>}
        {s.on_air && <span className="tally">PGM</span>}
      </span>
      {alarm && <span className={`badge badge-${alarm.severity}`}>{alarmBadge(alarm, now)}</span>}
      <span className="tile-foot">
        <span className="mono">{s.metrics.timecode ?? "--:--:--:--"}</span>
        {s.metrics.loudness_lufs !== null && <span className="tile-lufs">{s.metrics.loudness_lufs} LUFS</span>}
        <span className="meters" aria-hidden>
          {(audio ?? [-90, -90]).map((db, i) => (
            <span className="meter" key={i}>
              <span className={`meter-fill m-${meterTone(db)}`} style={{ height: `${meterPct(db)}%` }} />
            </span>
          ))}
        </span>
      </span>
    </button>
  );
}
