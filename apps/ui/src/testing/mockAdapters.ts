/** Adapters for component tests: mock data with no latency and no background timers. */
import type { Adapters, LayoutStore, StoredLayout } from "../adapters/ports";
import { MockChat, MockSreData, MockVoice } from "../adapters/mock/mockAdapters";
import { Logger, MemorySink } from "../lib/log";
import { MockOperatorChat, MockOperatorData, MockSourceFeed } from "../adapters/mock/mockOperator";
import { MockChatLink } from "../adapters/mock/mockChat";
import { MockActivity } from "../adapters/mock/mockActivity";
import { MockPhoneCalls } from "../adapters/mock/mockPhoneCalls";
import { MockPhoneControls } from "../adapters/mock/mockPhoneControls";
import { MockPhoneEvents } from "../adapters/mock/mockPhoneEvents";
import { MockAuth } from "../adapters/mock/mockAuth";

export class MemoryLayout implements LayoutStore {
  saved: StoredLayout | null = null;
  async load() {
    return this.saved;
  }
  async save(l: StoredLayout) {
    this.saved = l;
  }
}

export function testAdapters(overrides: Partial<Adapters> = {}): Adapters & { feed: MockSourceFeed; logs: MemorySink } {
  const feed = new MockSourceFeed(Date.now, 0);
  const logs = new MemorySink();
  const chat = new MockChatLink({ sre: new MockChat(0), operator: new MockOperatorChat(feed, 0) });
  return {
    mode: "mock",
    sre: new MockSreData(Date.now, 0, 0),
    layout: new MemoryLayout(),
    operator: new MockOperatorData(feed, Date.now, 0),
    sources: feed,
    voice: new MockVoice(0),
    chat,
    conversations: chat.store,
    activity: new MockActivity(Date.now, 0),
    phoneEvents: new MockPhoneEvents(Date.now, 0),
    phoneCalls: new MockPhoneCalls(Date.now, 0),
    phoneControls: new MockPhoneControls(Date.now, 0),
    log: new Logger([logs], "test-session", "debug"),
    auth: new MockAuth("admin"),
    feed,
    logs,
    ...overrides,
  };
}
