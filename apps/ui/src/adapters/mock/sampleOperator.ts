/**
 * Sample multiviewer wall for the SIMULATED estate: 28 sources, two layouts, alarms that match the SRE sample
 * (INC-2041 lip-sync on CH-04, INC-2039 subtitles on CH-11). Thumbnails are generated SVG stills.
 */
import type {
  AlarmKind,
  MetricSeries,
  SourceAlarm,
  SourceDetail,
  SourceState,
  TimelineEntry,
  WallLayout,
} from "../../contracts";

const MIN = 60_000;
const iso = (now: number, minutesAgo: number) => new Date(now - minutesAgo * MIN).toISOString();

// ------------------------------------------------------------------ thumbnails
type Scene = "sport" | "news" | "biz" | "movie" | "kids" | "life" | "docs" | "music" | "region" | "weather" | "black" | "bars";

const SKY: Record<Exclude<Scene, "black" | "bars">, [string, string, string?]> = {
  sport: ["#24507a", "#1d3b5c", "#3b8f4a"],
  news: ["#3a4f8c", "#0e1530"],
  biz: ["#16455e", "#0d2232"],
  movie: ["#7a4a2a", "#120a07"],
  kids: ["#ffb84d", "#7c6cff"],
  life: ["#c9a27a", "#4a3a30"],
  docs: ["#7fb0c9", "#2a4a3a", "#1d3328"],
  music: ["#c06cff", "#1a0d30"],
  region: ["#5f7a54", "#26331f"],
  weather: ["#3fa7a0", "#0f3048"],
};

/** A small 16:9 SVG still, as a data: URL (what a multiviewer thumbnail would be). */
export function sceneThumb(scene: Scene): string {
  let body: string;
  if (scene === "black") body = `<rect width="320" height="180" fill="#000"/>`;
  else if (scene === "bars")
    body = ["#c0c0c0", "#c0c000", "#00c0c0", "#00c000", "#c000c0", "#c00000", "#0000c0"]
      .map((c, i) => `<rect x="${(i * 320) / 7}" width="${320 / 7 + 1}" height="180" fill="${c}"/>`)
      .join("");
  else {
    const [a, b, ground] = SKY[scene];
    const people = ["sport", "news", "life", "kids"].includes(scene);
    const lower = ["sport", "news", "biz", "weather"].includes(scene);
    body =
      `<defs><linearGradient id="g" x1="0" y1="0" x2="0.4" y2="1"><stop offset="0" stop-color="${a}"/><stop offset="1" stop-color="${b}"/></linearGradient></defs>` +
      `<rect width="320" height="180" fill="url(#g)"/>` +
      (ground ? `<rect y="70" width="320" height="110" fill="${ground}"/>` : "") +
      (people ? `<path d="M122 150v-52a26 26 0 0 1 52 0v52z" fill="#0a0f1e" opacity=".55"/><circle cx="148" cy="62" r="15" fill="#0a0f1e" opacity=".55"/>` : "") +
      (lower ? `<rect x="18" y="140" width="170" height="20" fill="#0b1120" opacity=".8"/><rect x="18" y="140" width="4" height="20" fill="#7c8cff"/>` : "");
  }
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180">${body}</svg>`)}`;
}

// ------------------------------------------------------------------ sources
interface Seed {
  id: string;
  channel: string | null;
  name: string;
  side: "A" | "B" | null;
  role: SourceState["role"];
  group: string;
  scene: Scene;
  onAir: boolean;
  level: number; // typical audio peak dBFS
  lufs: number | null;
  lipsync?: number;
  encoder?: string;
  alarm?: { kind: AlarmKind; severity: SourceAlarm["severity"]; minAgo: number; value: string | null; incident: string | null; note: string };
}

const CHANNELS: [string, string, Scene][] = [
  ["CH-01", "News", "news"],
  ["CH-02", "News 24", "news"],
  ["CH-03", "Business", "biz"],
  ["CH-04", "Sports", "sport"],
  ["CH-05", "Sports 2", "sport"],
  ["CH-06", "Lifestyle", "life"],
  ["CH-07", "Movies", "movie"],
  ["CH-08", "Docs", "docs"],
  ["CH-09", "Music", "music"],
  ["CH-10", "Regional", "region"],
  ["CH-11", "Kids", "kids"],
  ["CH-12", "Weather", "weather"],
];

function seeds(): Seed[] {
  const out: Seed[] = [];
  for (const [ch, name, scene] of CHANNELS) {
    const n = ch.slice(3);
    out.push({ id: `${ch}-A`, channel: ch, name, side: "A", role: "playout", group: "Playout A", scene, onAir: true, level: -12, lufs: -23, encoder: `ENC-A${n}` });
  }
  for (const [ch, name, scene] of CHANNELS) {
    const n = ch.slice(3);
    out.push({ id: `${ch}-B`, channel: ch, name, side: "B", role: "backup", group: "Playout B (backup)", scene, onAir: false, level: -12, lufs: -23, encoder: `ENC-B${n}` });
  }
  out.push(
    { id: "LINK-1", channel: null, name: "Stadium feed", side: null, role: "contribution", group: "Contribution", scene: "black", onAir: false, level: -90, lufs: null },
    { id: "LINK-2", channel: null, name: "Live link 2", side: null, role: "contribution", group: "Contribution", scene: "news", onAir: false, level: -14, lufs: -24 },
    { id: "STU-1", channel: null, name: "Studio 1", side: null, role: "studio", group: "Contribution", scene: "news", onAir: false, level: -16, lufs: -24 },
    { id: "STU-2", channel: null, name: "Studio 2", side: null, role: "studio", group: "Contribution", scene: "bars", onAir: false, level: -20, lufs: null },
  );
  const patch = (id: string, p: Partial<Seed>) => Object.assign(out.find((s) => s.id === id)!, p);
  patch("CH-04-A", {
    lipsync: 180,
    encoder: "ENC-A2",
    alarm: { kind: "lipsync", severity: "critical", minAgo: 23, value: "+180 ms", incident: "INC-2041", note: "Proposed switching to B; waiting for approval" },
  });
  patch("CH-02-A", {
    level: -4,
    lufs: -14,
    alarm: { kind: "loudness", severity: "warning", minAgo: 6, value: "-14 LUFS", incident: "INC-2038", note: "Ad break only; monitoring" },
  });
  patch("CH-11-A", {
    alarm: { kind: "subtitles", severity: "warning", minAgo: 4, value: null, incident: "INC-2039", note: "Late subtitle file found; on the SRE bridge" },
  });
  patch("LINK-1", {
    alarm: { kind: "black", severity: "critical", minAgo: 0.2, value: null, incident: null, note: "Checking the link with contribution" },
  });
  return out;
}

const pad = (n: number) => String(Math.floor(n)).padStart(2, "0");
export function timecode(now: number): string {
  const d = new Date(now);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}:${pad((d.getMilliseconds() / 40) % 25)}`;
}

export function buildSources(now: number = Date.now()): SourceState[] {
  return seeds().map((s) => {
    const alarms: SourceAlarm[] = s.alarm
      ? [{ kind: s.alarm.kind, severity: s.alarm.severity, since: iso(now, s.alarm.minAgo), value: s.alarm.value, incident_id: s.alarm.incident, miva_note: s.alarm.note }]
      : [];
    const silent = s.level <= -80;
    return {
      id: s.id,
      channel: s.channel,
      name: s.name,
      side: s.side,
      role: s.role,
      group: s.group,
      on_air: s.onAir,
      status: s.id === "STU-2" ? "idle" : alarms.some((a) => a.severity === "critical") ? "critical" : alarms.length ? "warning" : "ok",
      alarms,
      metrics: {
        loudness_lufs: s.lufs,
        audio_dbfs: silent ? [-90, -90] : [s.level, s.level - 1.5],
        lipsync_ms: s.role === "playout" || s.role === "backup" ? (s.lipsync ?? 0) : null,
        video_format: s.scene === "black" ? null : "1080i50",
        encoder: s.encoder ?? null,
        timecode: s.scene === "black" ? null : timecode(now),
      },
      thumbnail_url: sceneThumb(s.scene),
      updated_at: new Date(now).toISOString(),
    };
  });
}

// ------------------------------------------------------------------ layouts
const cell = (source_id: string, x: number, y: number, w = 1, h = 1) => ({ source_id, x, y, w, h });

export const LAYOUTS: WallLayout[] = [
  {
    id: "evening-4x4",
    name: "Evening 4×4",
    multiviewer_id: "MV-2",
    columns: 4,
    rows: 4,
    cells: [
      cell("CH-04-A", 0, 0, 2, 2),
      cell("CH-01-A", 2, 0),
      cell("CH-02-A", 3, 0),
      cell("CH-03-A", 2, 1),
      cell("CH-04-B", 3, 1),
      cell("CH-05-A", 0, 2),
      cell("CH-06-A", 1, 2),
      cell("CH-07-A", 2, 2),
      cell("CH-08-A", 3, 2),
      cell("CH-09-A", 0, 3),
      cell("CH-11-A", 1, 3),
      cell("LINK-1", 2, 3),
      cell("STU-2", 3, 3),
    ],
  },
  {
    id: "sports-3x3",
    name: "Sports focus 3×3",
    multiviewer_id: "MV-2",
    columns: 3,
    rows: 3,
    cells: [
      cell("CH-04-A", 0, 0, 2, 2),
      cell("CH-04-B", 2, 0),
      cell("CH-05-A", 2, 1),
      cell("LINK-1", 0, 2),
      cell("LINK-2", 1, 2),
      cell("CH-05-B", 2, 2),
    ],
  },
];

// ------------------------------------------------------------------ detail
/** 30 minutes of lip-sync readings, one every 30 s. CH-04 A jumps to +180 ms at the failover (23 min ago). */
export function lipsyncHistory(source: SourceState, now: number): MetricSeries {
  const failover = source.id === "CH-04-A" ? 23 : null;
  const points: [string, number][] = [];
  for (let m = 30; m >= 0; m -= 0.5) {
    const wobble = Math.round(Math.sin(m * 2.3 + source.id.length) * 4);
    const v = failover !== null && m <= failover ? 180 + wobble : wobble;
    points.push([iso(now, m), v]);
  }
  return { source_id: source.id, metric: "lipsync_ms", unit: "ms", points };
}

export function sourceTimeline(id: string, now: number): TimelineEntry[] {
  const e = (minAgo: number, actor: string, event: string): TimelineEntry => ({ ts: iso(now, minAgo), actor, event });
  if (id.startsWith("CH-04"))
    return [
      e(23, "Monitor", "Encoder ENC-A1 failed; A moved to ENC-A2"),
      e(22.5, "Probe", "Lip-sync alarm on A: +180 ms"),
      e(22, "MIVA", "Opened INC-2041 (SEV1) and paged playout on-call"),
      e(20, "MIVA", "Joined the SRE bridge"),
      e(3, "MIVA", "Proposed switching CH-04 to B"),
    ];
  if (id === "CH-11-A") return [e(4, "Probe", "Subtitles missing on the 22:00 block"), e(3.5, "MIVA", "Found the late subtitle file; raised on the SRE bridge")];
  if (id === "CH-02-A") return [e(6, "Probe", "Loudness -14 LUFS in the ad break"), e(5.5, "MIVA", "Ad break only; monitoring")];
  if (id === "LINK-1") return [e(0.2, "Probe", "Black on the stadium feed"), e(0.1, "MIVA", "Checking the link with contribution")];
  return [];
}

export function buildDetail(sources: SourceState[], id: string, now: number): SourceDetail {
  const s = sources.find((x) => x.id === id);
  if (!s) throw new Error(`Unknown source ${id}`);
  const pair = s.channel && s.side ? sources.find((x) => x.channel === s.channel && x.side !== s.side) ?? null : null;
  const history = s.metrics.lipsync_ms === null ? [] : [lipsyncHistory(s, now), ...(pair ? [lipsyncHistory(pair, now)] : [])];
  return {
    source_id: s.id,
    pair_id: pair?.id ?? null,
    incident_id: s.alarms.find((a) => a.incident_id)?.incident_id ?? pair?.alarms.find((a) => a.incident_id)?.incident_id ?? null,
    history,
    timeline: sourceTimeline(s.id, now),
  };
}
