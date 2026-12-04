/**
 * Sample-mode chat: conversations kept in this browser tab, replies from the scripted sample chats (MockChat on the
 * SRE console, MockOperatorChat on the operator console). Closing writes a template description, like the
 * backend's compaction agent does when it has no model. Nothing leaves the browser.
 */
import type {
  ChatContext,
  ConsoleKind,
  ConversationInfo,
  ConversationTurn,
  FormField,
  PendingAction,
  ReportOutcome,
  TicketFormView,
  VoiceApprovalResult,
  WidgetSpec,
} from "../../contracts";
import type { ChatLink, ChatReply, ChatState, ConversationStore, MivaChat, Unsubscribe, VoiceContext } from "../ports";

const ONE_LINE = (t: string, n: number) => {
  const s = t.replace(/\s+/g, " ").trim();
  return s.length <= n ? s : `${s.slice(0, n - 1).trimEnd()}…`;
};

/** In-memory conversations (the backend's /conversations, for sample mode and tests). */
export class MockConversations implements ConversationStore {
  readonly items = new Map<string, { info: ConversationInfo; turns: ConversationTurn[] }>();

  constructor(private readonly now: () => number = Date.now) {}

  async list(console: ConsoleKind): Promise<ConversationInfo[]> {
    return [...this.items.values()]
      .map((c) => c.info)
      .filter((i) => i.console === console)
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
  }

  async rename(id: string, title: string): Promise<ConversationInfo> {
    const c = this.must(id);
    c.info = { ...c.info, title: ONE_LINE(title, 80), title_by_user: true };
    return c.info;
  }

  async remove(id: string): Promise<void> {
    if (!this.items.delete(id)) throw new Error("conversation not found");
  }

  create(console: ConsoleKind): ConversationInfo {
    const at = new Date(this.now()).toISOString();
    const hex = Array.from(crypto.getRandomValues(new Uint8Array(6)), (b) => b.toString(16).padStart(2, "0")).join("");
    const info: ConversationInfo = {
      conversation_id: `CONV-${hex}`,
      console,
      seat: "console:sample",
      title: "New conversation",
      title_by_user: false,
      status: "open",
      description: null,
      turns: 0,
      compacted_through: 0,
      compactions: 0,
      created_at: at,
      updated_at: at,
      compacted_at: null,
      closed_at: null,
    };
    this.items.set(info.conversation_id, { info, turns: [] });
    return info;
  }

  get(id: string) {
    return this.items.get(id) ?? null;
  }

  append(id: string, turn: Omit<ConversationTurn, "at" | "tool">): ConversationInfo {
    const c = this.must(id);
    const at = new Date(this.now()).toISOString();
    c.turns.push({ ...turn, at, tool: null });
    c.info = { ...c.info, turns: c.turns.length, updated_at: at, status: "open", closed_at: null };
    return c.info;
  }

  /** What the compaction agent does without a model: title from the first question, a short description. */
  close(id: string): ConversationInfo {
    const c = this.must(id);
    const first = c.turns.find((t) => t.role === "user")?.text;
    const at = new Date(this.now()).toISOString();
    c.info = {
      ...c.info,
      status: "closed",
      closed_at: at,
      updated_at: at,
      compacted_through: c.turns.length,
      compactions: c.info.compactions + 1,
      compacted_at: at,
      title: c.info.title_by_user ? c.info.title : first ? ONE_LINE(first, 60) : c.info.title,
      description: first ? ONE_LINE(`Asked MIVA: ${first}. ${c.turns.length} messages.`, 200) : "Chat with MIVA",
    };
    return c.info;
  }

  private must(id: string) {
    const c = this.items.get(id);
    if (!c) throw new Error("conversation not found");
    return c;
  }
}

export class MockChatLink implements ChatLink {
  private convCbs = new Set<(i: ConversationInfo, t: ConversationTurn[] | null) => void>();
  private replyCbs = new Set<(r: ChatReply) => void>();
  private partialCbs = new Set<(textSoFar: string) => void>();
  private stateCbs = new Set<(s: ChatState, d?: string) => void>();
  private console: ConsoleKind = "operator";
  private id: string | null = null;
  private context: VoiceContext | null = null;

  constructor(
    private readonly replies: Record<ConsoleKind, MivaChat>,
    readonly store: MockConversations = new MockConversations(),
  ) {}

  async open(console: ConsoleKind, conversationId: string | null): Promise<void> {
    this.console = console;
    const c = conversationId ? this.store.get(conversationId) : null;
    this.id = c && c.info.console === console ? c.info.conversation_id : null;
    if (c && this.id) this.convCbs.forEach((cb) => cb(c.info, [...c.turns]));
    this.emit("ready");
  }

  async send(text: string): Promise<void> {
    if (!this.id) {
      const info = this.store.create(this.console);
      this.id = info.conversation_id;
      this.convCbs.forEach((cb) => cb(info, []));
    }
    const id = this.id;
    this.store.append(id, { role: "user", text });
    this.emit("thinking");
    const ctx: ChatContext = {
      console: this.console,
      ...(this.context?.source_id ? { source_id: this.context.source_id } : {}),
      ...(this.context?.incident_id ? { incident_id: this.context.incident_id } : {}),
    };
    let reply = "";
    let widget: WidgetSpec | undefined;
    for await (const ev of this.replies[this.console].send([], text, undefined, ctx)) {
      if (ev.type === "text") {
        reply += ev.delta;
        if (this.id === id) this.partialCbs.forEach((cb) => cb(reply)); // streamed, like the live chat
      } else if (ev.type === "widget") widget = ev.spec;
    }
    if (this.id !== id) return; // closed or switched meanwhile
    const info = this.store.append(id, { role: "miva", text: reply });
    this.replyCbs.forEach((cb) => cb({ role: "miva", text: reply, ...(widget ? { widget } : {}) }));
    this.convCbs.forEach((cb) => cb(info, null));
    this.emit("ready");
  }

  setContext(context: VoiceContext): void {
    this.context = context;
  }

  async close(): Promise<ConversationInfo | null> {
    if (!this.id) return null;
    this.emit("closing");
    const info = this.store.close(this.id);
    this.id = null;
    this.convCbs.forEach((cb) => cb(info, null));
    this.emit("idle");
    return info;
  }

  disconnect(): void {
    this.emit("idle");
  }

  onConversation(cb: (i: ConversationInfo, t: ConversationTurn[] | null) => void): Unsubscribe {
    this.convCbs.add(cb);
    return () => this.convCbs.delete(cb);
  }
  onReply(cb: (r: ChatReply) => void): Unsubscribe {
    this.replyCbs.add(cb);
    return () => this.replyCbs.delete(cb);
  }
  onPartial(cb: (textSoFar: string) => void): Unsubscribe {
    this.partialCbs.add(cb);
    return () => this.partialCbs.delete(cb);
  }
  onState(cb: (s: ChatState, d?: string) => void): Unsubscribe {
    this.stateCbs.add(cb);
    return () => this.stateCbs.delete(cb);
  }

  // Sample mode: chat answers from sample data; the ticket form and approval cards come from live MIVA only.
  onForm(_cb: (f: TicketFormView) => void): Unsubscribe {
    return () => undefined;
  }
  onTicket(_cb: (o: ReportOutcome) => void): Unsubscribe {
    return () => undefined;
  }
  onApproval(_cb: (p: PendingAction) => void): Unsubscribe {
    return () => undefined;
  }
  onApprovalResult(_cb: (r: VoiceApprovalResult) => void): Unsubscribe {
    return () => undefined;
  }
  async confirmTicket(_accept: boolean): Promise<void> {}
  async editForm(_field: FormField, _value: string): Promise<void> {}
  async decideApproval(_token: string, _approved: boolean): Promise<void> {}

  private emit(s: ChatState, d?: string) {
    this.stateCbs.forEach((cb) => cb(s, d));
  }
}
