/** Composition root for the UI: the only place that picks concrete adapters. */
import type { UiConfig } from "../config";
import { ConsoleSink, HttpLogSink, Logger, type LogSink } from "../lib/log";
import { HttpChat, HttpOperatorData, HttpSourceFeed, HttpSreData } from "./live/httpAdapters";
import { WsVoice } from "./live/wsVoice";
import { LocalLayoutStore } from "./localLayout";
import { MockChat, MockSreData, MockVoice } from "./mock/mockAdapters";
import { MockOperatorChat, MockOperatorData, MockSourceFeed } from "./mock/mockOperator";
import type { Adapters } from "./ports";

export function createAdapters(cfg: UiConfig): Adapters {
  const session = `console-${crypto.randomUUID()}`;
  const layout = new LocalLayoutStore();
  const sinks: LogSink[] = [new ConsoleSink()];
  if (cfg.dataSource === "live") sinks.push(new HttpLogSink(`${cfg.backendUrl}/ui/logs`));
  const log = new Logger(sinks, session, cfg.logLevel);

  if (cfg.dataSource === "live") {
    return {
      mode: "live",
      sre: new HttpSreData(cfg.backendUrl, undefined, undefined, log),
      chat: new HttpChat(cfg.backendUrl, undefined, "/sre/chat", log),
      layout,
      operator: new HttpOperatorData(cfg.backendUrl, undefined, undefined, log),
      sources: new HttpSourceFeed(cfg.backendUrl, undefined, undefined, log),
      operatorChat: new HttpChat(cfg.backendUrl, undefined, "/operator/chat", log),
      voice: new WsVoice(cfg.voiceUrl, session, cfg.micSampleRate, cfg.speakerSampleRate),
      log,
    };
  }
  const feed = new MockSourceFeed();
  return {
    mode: "mock",
    // Sample-data demo of the critical alert: open #/sre?demo=alert (raised 4 s after load).
    sre: new MockSreData(Date.now, 150, 25_000, window.location.hash.includes("demo=alert") ? 4000 : 0),
    chat: new MockChat(),
    layout,
    operator: new MockOperatorData(feed),
    sources: feed,
    operatorChat: new MockOperatorChat(feed),
    voice:
      cfg.voiceSource === "live" ? new WsVoice(cfg.voiceUrl, session, cfg.micSampleRate, cfg.speakerSampleRate) : new MockVoice(),
    log,
  };
}

export type { Adapters } from "./ports";
