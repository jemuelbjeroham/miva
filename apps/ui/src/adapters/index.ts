/** Composition root for the UI: the only place that picks concrete adapters. */
import type { UiConfig } from "../config";
import { ConsoleSink, HttpLogSink, Logger, type LogSink } from "../lib/log";
import { HttpConversations, HttpOperatorData, HttpSourceFeed, HttpSreData } from "./live/httpAdapters";
import { HttpAuth } from "./live/httpAuth";
import { MockAuth } from "./mock/mockAuth";
import { WsActivity } from "./live/wsActivity";
import { HttpPhoneControls } from "./live/httpPhoneControls";
import { WsPhoneCalls } from "./live/wsPhoneCalls";
import { WsPhoneEvents } from "./live/wsPhoneEvents";
import { WsChat } from "./live/wsChat";
import { WsVoice } from "./live/wsVoice";
import { LocalLayoutStore } from "./localLayout";
import { MockActivity } from "./mock/mockActivity";
import { MockPhoneCalls } from "./mock/mockPhoneCalls";
import { MockPhoneControls } from "./mock/mockPhoneControls";
import { MockPhoneEvents } from "./mock/mockPhoneEvents";
import { MockChat, MockSreData, MockVoice } from "./mock/mockAdapters";
import { MockChatLink } from "./mock/mockChat";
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
      layout,
      operator: new HttpOperatorData(cfg.backendUrl, undefined, undefined, log),
      sources: new HttpSourceFeed(cfg.backendUrl, undefined, undefined, log),
      voice: new WsVoice(cfg.voiceUrl, session, cfg.micSampleRate, cfg.speakerSampleRate),
      chat: new WsChat(cfg.voiceUrl, log),
      conversations: new HttpConversations(cfg.backendUrl, undefined, log),
      activity: new WsActivity(cfg.backendUrl, undefined, undefined, log),
      phoneEvents: new WsPhoneEvents(cfg.backendUrl, undefined, log),
      phoneCalls: new WsPhoneCalls(cfg.backendUrl, undefined, log),
      phoneControls: new HttpPhoneControls(cfg.backendUrl, log),
      log,
      auth: new HttpAuth(cfg.backendUrl, undefined, log),
    };
  }
  const feed = new MockSourceFeed();
  // The operator wall follows the real multiviewer (backend /operator/*) unless VITE_OPERATOR_SOURCE=mock.
  const liveWall = cfg.operatorSource === "live";
  // Talk and chat reach the real MIVA (voice agent + backend) unless VITE_VOICE_SOURCE=mock: chat follows voice.
  const liveMiva = cfg.voiceSource === "live";
  const sampleChat = new MockChatLink({ sre: new MockChat(), operator: new MockOperatorChat(feed) });
  return {
    mode: "mock",
    // Sample-data demo of the critical alert: open #/sre?demo=alert (raised 4 s after load).
    sre: new MockSreData(Date.now, 150, 25_000, window.location.hash.includes("demo=alert") ? 4000 : 0),
    layout,
    operator: liveWall ? new HttpOperatorData(cfg.backendUrl, undefined, undefined, log) : new MockOperatorData(feed),
    sources: liveWall ? new HttpSourceFeed(cfg.backendUrl, undefined, undefined, log) : feed,
    voice: liveMiva ? new WsVoice(cfg.voiceUrl, session, cfg.micSampleRate, cfg.speakerSampleRate) : new MockVoice(),
    chat: liveMiva ? new WsChat(cfg.voiceUrl, log) : sampleChat,
    conversations: liveMiva ? new HttpConversations(cfg.backendUrl, undefined, log) : sampleChat.store,
    // MIVA's live activity comes from the real backend whenever talk and chat do (VITE_VOICE_SOURCE=mock: sample).
    activity: liveMiva ? new WsActivity(cfg.backendUrl, undefined, undefined, log) : new MockActivity(),
    phoneEvents: liveMiva ? new WsPhoneEvents(cfg.backendUrl, undefined, log) : new MockPhoneEvents(),
    phoneCalls: liveMiva ? new WsPhoneCalls(cfg.backendUrl, undefined, log) : new MockPhoneCalls(),
    phoneControls: liveMiva ? new HttpPhoneControls(cfg.backendUrl, log) : new MockPhoneControls(),
    log,
    // Sign-in follows the data: the real backend's accounts whenever MIVA is live, else the sample admin / admin.
    auth: liveMiva || liveWall ? new HttpAuth(cfg.backendUrl, undefined, log) : new MockAuth(),
  };
}

export type { Adapters } from "./ports";
