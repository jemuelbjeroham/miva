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
import type { ActivityItem, AlertEvent, ChatEvent, ChatOutFrame, ChatTurn, ConsoleEvent, ConversationInfo } from "./contracts";
import { MockSreData, MockVoice, draftSpec } from "./adapters/mock/mockAdapters";
import { voiceContext } from "./operator/OperatorPage";
import { sreContext } from "./sre/SrePage";
import { DEFAULT_LAYOUT } from "./sre/layout";
import { MockOperatorData, MockSourceFeed } from "./adapters/mock/mockOperator";
import { Logger, MemorySink } from "./lib/log";
import { MockConversations } from "./adapters/mock/mockChat";
import { MockActivity } from "./adapters/mock/mockActivity";
import { MockPhoneCalls } from "./adapters/mock/mockPhoneCalls";
import { MockPhoneControls } from "./adapters/mock/mockPhoneControls";
import { MockPhoneEvents } from "./adapters/mock/mockPhoneEvents";
import { MockAuth } from "./adapters/mock/mockAuth";

const NOW = Date.parse("2026-11-29T22:04:00Z");
const DIR = resolve(dirname(fileURLToPath(import.meta.url)), "../../../libs/contracts/tests/fixtures/console");
const UPDATE = process.env.UPDATE_FIXTURES === "1";

/** The mock voice's scripted intake, run to the end: its last form frame and its ticket frame. */
async function voiceFrame(kind: "form" | "ticket"): Promise<unknown> {
  const voice = new MockVoice(0);
  let form: unknown = null;
  let ticket: unknown = null;
  voice.onForm((f) => (form = { type: "form", form: f }));
  voice.onTicket((o) => (ticket = { type: "ticket", outcome: o }));
  voice.setContext({ console: "operator", source_id: "CH-04-A" });
  await voice.start();
  await new Promise((r) => setTimeout(r, 20));
  if (kind === "form") return form;
  await voice.confirmTicket(true);
  return ticket;
}

/** A sample-mode conversation, closed (described), with a fixed id so the fixture is stable. */
function conversation(): { info: ConversationInfo; turns: unknown[] } {
  const store = new MockConversations(() => NOW);
  const { conversation_id } = store.create("operator");
  store.append(conversation_id, { role: "user", text: "CH-04 A is black on air" });
  store.append(conversation_id, { role: "miva", text: "Ticket T-1001 raised, SEV1." });
  const info = { ...store.close(conversation_id), conversation_id: "CONV-0123456789ab" };
  return { info, turns: store.get(conversation_id)!.turns };
}

/** The sample activity stream, with the executor's action approved (pending card + the item that settles it). */
async function activityStream(): Promise<ActivityItem[]> {
  const feed = new MockActivity(() => NOW, 0);
  const items: ActivityItem[] = [];
  feed.subscribe((i) => items.push(i));
  await feed.decide("SAMPLE-restart-ch04", true);
  return items;
}

/** Dismiss all on the sample notices, then a revert: the result and the person's history. */
async function triageHistory(): Promise<Record<string, unknown>> {
  const sre = new MockSreData(() => NOW, 0, 0);
  const dismissed = await sre.dismissAllTriage();
  await sre.revertTriage("TRI-0002");
  return { "dismiss_all.json": dismissed, "user_history.json": await sre.myHistory() };
}

/** The sample phone events stream, played to the end: event, lane and stats frames. */
function phoneCallsStream(): unknown[] {
  const frames: unknown[] = [];
  new MockPhoneCalls(() => NOW, 0).subscribe((f) => frames.push(f));
  return frames;
}

function phoneEventsStream(): unknown[] {
  const frames: unknown[] = [];
  new MockPhoneEvents(() => NOW, 0).subscribe((f) => frames.push(f));
  return frames;
}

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
  const auth = new MockAuth(null, clock);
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
    "close_reviews.json": await sre.closeReviews(),
    "close_decision.json": { action: "monitor", details: (await sre.closeReviews())[0].details },
    "close_outcome.json": await new MockSreData(() => NOW, 0, 0).decideClose(
      "INC-2035",
      "close",
      (await sre.closeReviews())[0].details,
    ),
    "triage.json": await sre.triage(),
    "auth_config.json": await auth.config(),
    "session_info.json": await auth.login("admin", "admin"),
    "users.json": await auth.users(),
    "login_request.json": { username: "admin", password: "admin" },
    "user_create.json": { username: "sam", display_name: "Sam Reyes", role: "sre", password: "a-long-password", email: null },
    "user_update.json": { role: "operator", disabled: false },
    "triage_decision.json": { action: "raise_ticket" },
    ...(await triageHistory()),
    "ui_log_batch.json": { records: logs.records, dropped: 0 },
    "voice_context_frame.json": { type: "context", ...voiceContext("CH-04-A", await feed.list(), new Set()) },
    "sre_voice_context_frame.json": { type: "context", ...sreContext(DEFAULT_LAYOUT, "7d", true) },
    "voice_form_frame.json": await voiceFrame("form"),
    "voice_ticket_frame.json": await voiceFrame("ticket"),
    "voice_interrupted_frame.json": { type: "interrupted" },
    "voice_approval_frame.json": {
      type: "approval",
      approval: {
        token: "tok-1",
        request: { incident_id: "console:s", tool: "restart_pod", args: { channel: "CH-04", system: "source" }, requested_by: "sre" },
        readback: "Run restart_pod (channel=CH-04, system=source)?",
        approver_roles: ["playout_sre", "shift_lead"],
        expires_at: new Date(NOW + 120_000).toISOString(),
        risk_tier: "medium",
      },
    },
    "voice_approval_result_frame.json": { type: "approval_result", token: "tok-1", status: "done", tool: "restart_pod", detail: "restart_pod was approved on the console and done." },
    "voice_approval_decision_frame.json": { type: "approval_decision", token: "tok-1", approved: true },
    "conversations.json": [conversation().info],
    "conversation_rename.json": { title: "Night shift CH-04" },
    "chat_conversation_frame.json": { type: "conversation", ...conversation() },
    "chat_message_frame.json": { type: "message", text: "What's wrong with CH-04?" } satisfies ChatOutFrame,
    "chat_close_frame.json": { type: "close" } satisfies ChatOutFrame,
    "activity_stream.json": await activityStream(),
    "phone_events_stream.json": phoneEventsStream(),
    "phone_calls_stream.json": phoneCallsStream(),
    "phone_controls.json": [
      await new MockPhoneControls(() => NOW, 0).state(),
      await new MockPhoneControls(() => NOW, 0).autoAnswer(false),
      await new MockPhoneControls(() => NOW, 0).bluetooth("disconnect"),
    ],
    "phone_control_requests.json": [{ action: "connect" }, { enabled: false }],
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
