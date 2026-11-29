const pad = (n: number) => String(Math.floor(n)).padStart(2, "0");

/** 00:38:12 */
export function clockDuration(fromIso: string, now: number): string {
  const s = Math.max(0, (now - Date.parse(fromIso)) / 1000);
  return `${pad(s / 3600)}:${pad((s % 3600) / 60)}:${pad(s % 60)}`;
}

/** 38m · 1h 12m · 2d 3h */
export function age(fromIso: string, now: number): string {
  return compactSeconds((now - Date.parse(fromIso)) / 1000);
}

export function compactSeconds(sec: number): string {
  const s = Math.max(0, Math.round(sec));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return s % 60 && m < 10 ? `${m}m ${pad(s % 60)}s` : `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return m % 60 ? `${h}h ${pad(m % 60)}m` : `${h}h`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}

/** 4:12 until expiry; null once expired. */
export function countdown(toIso: string, now: number): string | null {
  const s = Math.floor((Date.parse(toIso) - now) / 1000);
  if (s <= 0) return null;
  return `${Math.floor(s / 60)}:${pad(s % 60)}`;
}

/** 22:04 in the viewer's timezone. */
export function hhmm(iso: string): string {
  const d = new Date(iso);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

const WORDS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"];
export function countWord(n: number, lower = false): string {
  const w = n < WORDS.length ? WORDS[n] : String(n);
  return lower ? w.toLowerCase() : w;
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return n === 1 ? one : many;
}

export function initials(name: string): string {
  const parts = name.trim().split(/\s+/);
  return ((parts[0]?.[0] ?? "") + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase() || "?";
}

export function signed(n: number, unit = ""): string {
  return `${n > 0 ? "+" : n < 0 ? "−" : "±"}${Math.abs(n)}${unit}`;
}
