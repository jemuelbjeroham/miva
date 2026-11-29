/**
 * Contract fixtures: the mock adapters' payloads, written to libs/contracts/tests/fixtures/console/ and validated
 * by the Pydantic models in libs/contracts/miva_contracts/console.py (tests/test_console.py).
 *
 * This test fails when a mock payload no longer matches its committed fixture. After an intended change to the
 * wire shape, run `npm run fixtures` and commit the new JSON (the Python test then checks the backend models agree).
 */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import type { AlertEvent, ChatEvent, ChatTurn, ConsoleEvent } from "./contracts";
import { MockSreData, draftSpec } from "./adapters/mock/mockAdapters";
import { MockOperatorData, MockSourceFeed } from "./adapters/mock/mockOperator";
import { Logger, MemorySink } from "./lib/log";

const NOW = Date.parse("2026-11-29T22:04:00Z");
const DIR = resolve(dirname(fileURLToPath(import.meta.url)), "../../../libs/contracts/tests/fixtures/console");
const UPDATE = process.env.UPDATE_FIXTURES === "1";

async function payloads(): Promise<Record<string, unknown>> {
  const clock = () => NOW;
  const feed = new MockSourceFeed(clock, 0);
  const operator = new MockOperatorData(feed, clock, 0);
  const spec = draftSpec("Show SEV2s by channel this week", "w-sev2-week")!;
  const history: ChatTurn[] = [
    { role: "user", text: "What's wrong with CH-04?" },
    { role: "miva", text: "Audio is 180 ms late on A." },
  ];
  const chatEvents: ChatEvent[] = [{ type: "text", delta: "Here is " }, { type: "widget", spec }, { type: "error", message: "x" }, { type: "done" }];
  const alerts: AlertEvent[] = [];
  const sre = new MockSreData(clock, 0, 0);
  sre.subscribe((f) => f.type === "alert" && alerts.push(f));
  sre.raiseAlert("critical");
  const alert = alerts[0];
  const logs = new MemorySink();
  const log = new Logger([logs], "console-3f0c", "debug", { console: "operator" }, clock);
  log.info("wall.select", { source_id: "CH-04-A" });
  log.warn("http.failed", { trace_id: "4bf92f3577b34da6a3ce929d0e0e4736", method: "GET", route: "/operator/overview", status: 503, ms: 41 });
  log.info("chat.sent", { source_id: "CH-04-A", incident_id: "INC-2041", chars: 14, history_turns: 2 });
  const event: ConsoleEvent = { type: "approval", incident_id: "INC-2041", ts: new Date(NOW).toISOString() };
  return {
    "sre_snapshot.json": await new MockSreData(clock, 0, 0).snapshot("24h"),
    "operator_snapshot.json": await operator.snapshot(null),
    "sources.json": await feed.list(),
    "source_detail.json": await operator.sourceDetail("CH-04-A"),
    "source_stream_frame.json": { type: "sources", sources: (await feed.list()).slice(0, 2) },
    "chat_request.json": { history, text: "Switch it to B", context: { console: "operator", source_id: "CH-04-A", incident_id: "INC-2041" } },
    "chat_events.json": chatEvents,
    "console_event.json": event,
    "approval_decision.json": { approved: true },
    "alert_event.json": alert,
    "summaries.json": await sre.summaries(),
    "summary_decision.json": { summary: (await sre.summaries())[0].draft },
    "ui_log_batch.json": { records: logs.records, dropped: 0 },
  };
}

describe("contract fixtures", async () => {
  const all = await payloads();
  if (UPDATE) mkdirSync(DIR, { recursive: true });
  for (const [name, value] of Object.entries(all)) {
    it(`${name} matches the committed fixture`, () => {
      const path = resolve(DIR, name);
      const json = `${JSON.stringify(value, null, 2)}\n`;
      if (UPDATE) writeFileSync(path, json);
      expect(existsSync(path), `missing ${name}: run npm run fixtures`).toBe(true);
      expect(JSON.parse(readFileSync(path, "utf8"))).toEqual(JSON.parse(json));
    });
  }
});
