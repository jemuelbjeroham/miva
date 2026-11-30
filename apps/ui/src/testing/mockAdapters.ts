/** Adapters for component tests: mock data with no latency and no background timers. */
import type { Adapters, LayoutStore, StoredLayout } from "../adapters/ports";
import { MockChat, MockSreData, MockVoice } from "../adapters/mock/mockAdapters";
import { Logger, MemorySink } from "../lib/log";
import { MockOperatorChat, MockOperatorData, MockSourceFeed } from "../adapters/mock/mockOperator";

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
  return {
    mode: "mock",
    sre: new MockSreData(Date.now, 0, 0),
    chat: new MockChat(0),
    layout: new MemoryLayout(),
    operator: new MockOperatorData(feed, Date.now, 0),
    sources: feed,
    operatorChat: new MockOperatorChat(feed, 0),
    voice: new MockVoice(0),
    log: new Logger([logs], "test-session", "debug"),
    feed,
    logs,
    ...overrides,
  };
}
