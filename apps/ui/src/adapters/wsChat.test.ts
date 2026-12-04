import { describe, expect, it } from "vitest";
import type { ConversationInfo } from "../contracts";
import { WsChat } from "./live/wsChat";

class FakeSocket {
  static OPEN = 1;
  readyState = 0;
  sent: unknown[] = [];
  closed = false;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((m: { data: string }) => void) | null = null;
  constructor(readonly url: string) {}
  send(d: string) {
    this.sent.push(JSON.parse(d));
  }
  close() {
    this.closed = true;
  }
  open() {
    this.readyState = 1;
    this.onopen?.();
  }
  push(frame: unknown) {
    this.onmessage?.({ data: JSON.stringify(frame) });
  }
}

const info = (over: Partial<ConversationInfo> = {}) =>
  ({ conversation_id: "CONV-0123456789ab", console: "sre", status: "open", title: "New conversation", turns: 0 }) as ConversationInfo & typeof over;

function link() {
  const sockets: FakeSocket[] = [];
  (globalThis as { WebSocket?: unknown }).WebSocket = FakeSocket;
  const chat = new WsChat("http://voice", undefined, (url) => {
    const s = new FakeSocket(url);
    sockets.push(s);
    queueMicrotask(() => s.open());
    return s as unknown as WebSocket;
  });
  return { chat, sockets };
}

describe("WsChat", () => {
  it("starts a new conversation on the first message: context first, then the message", async () => {
    const { chat, sockets } = link();
    await chat.open("sre", null);
    expect(sockets).toHaveLength(0); // nothing is created on load
    chat.setContext({ console: "sre" });
    await chat.send("pods on CH-04?");
    expect(sockets[0].url).toBe("ws://voice/chat/new");
    expect(sockets[0].sent).toEqual([{ type: "context", console: "sre" }, { type: "message", text: "pods on CH-04?" }]);
  });

  it("hands the conversation, replies and cards to subscribers; reconnects to the same conversation", async () => {
    const { chat, sockets } = link();
    const seen: unknown[] = [];
    chat.onConversation((i, t) => seen.push(["conversation", i.conversation_id, t]));
    chat.onReply((r) => seen.push(["reply", r.text]));
    chat.onApproval((p) => seen.push(["approval", p.token]));
    await chat.open("sre", "CONV-0123456789ab");
    expect(sockets[0].url).toBe("ws://voice/chat/CONV-0123456789ab");
    const turn = { role: "user", text: "hi", at: "2026-11-30T21:00:00Z", tool: null };
    sockets[0].push({ type: "conversation", info: info(), turns: [turn] });
    sockets[0].push({ type: "transcript", role: "miva", text: "All pods up.", final: true });
    sockets[0].push({ type: "approval", approval: { token: "tok-1" } });
    sockets[0].push({ type: "conversation", info: info({ turns: 2 }), turns: [] });
    expect(seen).toEqual([
      ["conversation", "CONV-0123456789ab", [turn]],
      ["reply", "All pods up."],
      ["approval", "tok-1"],
      ["conversation", "CONV-0123456789ab", null],
    ]);
    sockets[0].onclose?.(); // dropped: the next tap reconnects to the same conversation
    await chat.decideApproval("tok-1", true);
    expect(sockets[1].url).toBe("ws://voice/chat/CONV-0123456789ab");
    expect(sockets[1].sent.at(-1)).toEqual({ type: "approval_decision", token: "tok-1", approved: true });
  });

  it("streams MIVA's reply: partial frames carry the reply so far, the final frame ends it", async () => {
    const { chat, sockets } = link();
    const seen: unknown[] = [];
    chat.onPartial((t) => seen.push(["partial", t]));
    chat.onReply((r) => seen.push(["reply", r.text]));
    await chat.open("sre", "CONV-0123456789ab");
    sockets[0].push({ type: "transcript", role: "miva", text: "Checking", final: false });
    sockets[0].push({ type: "transcript", role: "miva", text: "Checking the CH-04 logs.", final: false });
    sockets[0].push({ type: "transcript", role: "user", text: "ignored", final: false });
    sockets[0].push({ type: "transcript", role: "miva", text: "Checking the CH-04 logs.\n\nAll clear.", final: true });
    expect(seen).toEqual([
      ["partial", "Checking"],
      ["partial", "Checking the CH-04 logs."],
      ["reply", "Checking the CH-04 logs.\n\nAll clear."],
    ]);
  });

  it("close sends the close frame and resolves with the described conversation", async () => {
    const { chat, sockets } = link();
    await chat.open("operator", "CONV-0123456789ab");
    const done = chat.close();
    expect(sockets[0].sent.at(-1)).toEqual({ type: "close" });
    const closed = { ...info(), status: "closed", description: "Asked about CH-04." };
    sockets[0].push({ type: "conversation", info: closed, turns: [] });
    expect((await done)?.description).toBe("Asked about CH-04.");
    expect(sockets[0].closed).toBe(true);
    await chat.send("new topic");
    expect(sockets[1].url).toBe("ws://voice/chat/new");
  });
});
