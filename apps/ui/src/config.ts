/**
 * UI settings. Vite only exposes `VITE_*` variables at build time; nothing here is secret (the browser sees it all).
 * Defaults match `libs/config/miva_config/config.py` (backend :8000, voice agent :8010).
 */
import type { LogLevel } from "./contracts";
import { parseLevel } from "./lib/log";

export interface UiConfig {
  dataSource: "mock" | "live";
  backendUrl: string;
  voiceUrl: string;
  /** Voice audio formats: what the voice agent's WS /voice/{session} expects and sends. */
  micSampleRate: number;
  speakerSampleRate: number;
  refreshDebounceMs: number;
  /** Lowest level written (browser console; plus POST /ui/logs in live mode). */
  logLevel: LogLevel;
}

type Env = Record<string, string | undefined>;

export function readConfig(env: Env = import.meta.env as Env): UiConfig {
  const dataSource = env.VITE_DATA_SOURCE === "live" ? "live" : "mock";
  return {
    dataSource,
    backendUrl: (env.VITE_BACKEND_URL ?? "http://localhost:8000").replace(/\/$/, ""),
    voiceUrl: (env.VITE_VOICE_URL ?? "http://localhost:8010").replace(/\/$/, ""),
    micSampleRate: 16000,
    speakerSampleRate: 24000,
    refreshDebounceMs: 400,
    logLevel: parseLevel(env.VITE_LOG_LEVEL, dataSource === "live" ? "info" : "debug"),
  };
}

/** http(s)://host → ws(s)://host */
export function toWs(url: string): string {
  return url.replace(/^http/, "ws");
}
