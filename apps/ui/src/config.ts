/**
 * UI settings. Vite only exposes `VITE_*` variables at build time; nothing here is secret (the browser sees it all).
 * Defaults match `libs/config/miva_config/config.py` (backend :8000, voice agent :8010).
 */
import type { LogLevel } from "./contracts";
import { parseLevel } from "./lib/log";

export interface UiConfig {
  dataSource: "mock" | "live";
  /** Push-to-talk: the voice agent's WS /voice ("live", default), or the scripted MockVoice (explicit opt-in). */
  voiceSource: "mock" | "live";
  /** The operator wall (multiviewer sources, layouts): the backend's /operator/* ("live", default), or sample data
   * (VITE_OPERATOR_SOURCE=mock). Live in either data mode, so the wall follows the simulator while the SRE console
   * can stay on sample data. */
  operatorSource: "mock" | "live";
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
  // Live MIVA by default. Sample data (incidents, bridges, chats) only when asked for: VITE_DATA_SOURCE=mock.
  const dataSource = env.VITE_DATA_SOURCE === "mock" ? "mock" : "live";
  return {
    dataSource,
    // Talk always uses the real microphone and the voice agent, even while the console data is sample data.
    // The scripted voice is only for tests and offline demos, and only when asked for: VITE_VOICE_SOURCE=mock.
    voiceSource: env.VITE_VOICE_SOURCE === "mock" ? "mock" : "live",
    operatorSource: env.VITE_OPERATOR_SOURCE === "mock" ? "mock" : "live",
    backendUrl: resolveUrl(env.VITE_BACKEND_URL ?? "http://localhost:8000"),
    voiceUrl: resolveUrl(env.VITE_VOICE_URL ?? "http://localhost:8010"),
    micSampleRate: 16000,
    speakerSampleRate: 24000,
    refreshDebounceMs: 400,
    logLevel: parseLevel(env.VITE_LOG_LEVEL, dataSource === "live" ? "info" : "debug"),
  };
}

/** An absolute URL as given; a path ("/api", "/") on the page's own origin, so one build serves any host (the cloud
 * consoles sit behind one load balancer: /api -> backend, /voice + /chat -> voice agent). No trailing slash. */
export function resolveUrl(url: string, origin: string = globalThis.location?.origin ?? ""): string {
  return (url.startsWith("/") ? `${origin}${url}` : url).replace(/\/$/, "");
}

/** http(s)://host → ws(s)://host */
export function toWs(url: string): string {
  return url.replace(/^http/, "ws");
}
