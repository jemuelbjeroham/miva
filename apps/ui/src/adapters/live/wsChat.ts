/**
 * Text chat with the console's MIVA over the voice agent's WS /chat/{conversation_id | "new"}.
 *
 * Wire format (apps/voice-agent miva_voice/console/chat.py; models in libs/contracts miva_contracts/chat.py):
 *   browser -> agent  ChatOutFrame: context (first frame, and on every change), message, close, confirm,
 *                     form_edit, approval_decision
 *   agent -> browser  ChatInFrame: conversation (header; with the turns so far when opened), state, transcript
 *                     (MIVA's replies: `final: false` frames stream the reply so far, the `final: true` one ends
 *                     it), form, ticket, approval, approval_result
 * The same agent, tools, ticket form and approval cards as voice. The conversation is stored on the backend and
 * survives the socket: reopening it with its id brings the turns back. The seat comes from the transport.
 */
import type {
  ChatInFrame,
  ChatOutFrame,
  ConsoleKind,
  ConversationInfo,
  ConversationTurn,
  FormField,
  PendingAction,
  ReportOutcome,
  TicketFormView,
  VoiceApprovalResult,
} from "../../contracts";
import { toWs } from "../../config";
import { nullLogger, type Logger } from "../../lib/log";
import { wsTicket } from "../../lib/session";
import type { ChatLink, ChatReply, ChatState, Unsubscribe, VoiceContext } from "../ports";

type Cb<T extends unknown[]> = (...a: T) => void;

class Callbacks<T extends unknown[]> {
  private set = new Set<Cb<T>>();
  add(cb: Cb<T>): Unsubscribe {
    this.set.add(cb);
    return () => this.set.delete(cb);
  }
  emit(...a: T) {
    this.set.forEach((cb) => cb(...a));
  }
}

export type ChatSocketFactory = (url: string) => WebSocket;

export class WsChat implements ChatLink {
  private conv = new Callbacks<[ConversationInfo, ConversationTurn[] | null]>();
  private replies = new Callbacks<[ChatReply]>();
  private partials = new Callbacks<[string]>();
  private states = new Callbacks<[ChatState, string | undefined]>();
  private forms = new Callbacks<[TicketFormView]>();
  private tickets = new Callbacks<[ReportOutcome]>();
  private approvals = new Callbacks<[PendingAction]>();
  private approvalResults = new Callbacks<[VoiceApprovalResult]>();
  private ws: WebSocket | null = null;
  private opening: Promise<WebSocket> | null = null;
  private console: ConsoleKind = "operator";
  private id: string | null = null;
  private context: VoiceContext | null = null;
  private closing: ((info: ConversationInfo | null) => void) | null = null;
  private fresh = false; // the next conversation frame is the one sent on connect (it carries the turns)

  constructor(
    private readonly voiceUrl: string,
    private readonly log: Logger = nullLogger,
    private readonly socket: ChatSocketFactory = (url) => new WebSocket(url),
    private readonly closeTimeoutMs = 90_000,
  ) {}

  async open(console: ConsoleKind, conversationId: string | null): Promise<void> {
    if (this.ws && this.console === console && this.id === conversationId && conversationId) return;
    this.disconnect();
    this.console = console;
    this.id = conversationId;
    if (conversationId) await this.connect(); // a new conversation is created on the first message, not on load
  }

  async send(text: string): Promise<void> {
    await this.frame({ type: "message", text: text.slice(0, 4000) });
  }

  setContext(context: VoiceContext): void {
    this.context = context;
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(this.contextFrame()));
  }

  async close(): Promise<ConversationInfo | null> {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return null;
    this.emitState("closing");
    const done = new Promise<ConversationInfo | null>((resolve) => {
      const timer = setTimeout(() => finish(null), this.closeTimeoutMs);
      const finish = (info: ConversationInfo | null) => {
        clearTimeout(timer);
        this.closing = null;
        resolve(info);
      };
      this.closing = finish;
    });
    this.ws.send(JSON.stringify({ type: "close" } satisfies ChatOutFrame));
    const info = await done;
    this.log.info("chat.closed", { conversation_id: info?.conversation_id ?? null, described: !!info?.description });
    this.id = null;
    this.disconnect();
    return info;
  }

  disconnect(): void {
    const ws = this.ws;
    this.ws = null;
    this.opening = null;
    if (ws) {
      ws.onclose = null;
      ws.onmessage = null;
      ws.close();
    }
    this.closing?.(null);
    this.emitState("idle");
  }

  onConversation(cb: (info: ConversationInfo, turns: ConversationTurn[] | null) => void): Unsubscribe {
    return this.conv.add(cb);
  }
  onReply(cb: (reply: ChatReply) => void): Unsubscribe {
    return this.replies.add(cb);
  }
  onPartial(cb: (textSoFar: string) => void): Unsubscribe {
    return this.partials.add(cb);
  }
  onState(cb: (state: ChatState, detail?: string) => void): Unsubscribe {
    return this.states.add(cb);
  }
  onForm(cb: (f: TicketFormView) => void): Unsubscribe {
    return this.forms.add(cb);
  }
  onTicket(cb: (o: ReportOutcome) => void): Unsubscribe {
    return this.tickets.add(cb);
  }
  onApproval(cb: (p: PendingAction) => void): Unsubscribe {
    return this.approvals.add(cb);
  }
  onApprovalResult(cb: (r: VoiceApprovalResult) => void): Unsubscribe {
    return this.approvalResults.add(cb);
  }
  confirmTicket(accept: boolean): Promise<void> {
    return this.frame({ type: "confirm", accept });
  }
  editForm(field: FormField, value: string): Promise<void> {
    return this.frame({ type: "form_edit", field, value });
  }
  decideApproval(token: string, approved: boolean): Promise<void> {
    return this.frame({ type: "approval_decision", token, approved });
  }

  // ------------------------------------------------------------------ internals
  private contextFrame(): ChatOutFrame {
    return { ...this.context, type: "context", console: this.console };
  }

  /** Send a frame, connecting (to the same conversation) first if the socket is not open. */
  private async frame(frame: ChatOutFrame): Promise<void> {
    const ws = this.ws?.readyState === WebSocket.OPEN ? this.ws : await this.connect();
    ws.send(JSON.stringify(frame));
  }

  private connect(): Promise<WebSocket> {
    if (this.opening) return this.opening;
    this.emitState("connecting");
    this.opening = wsTicket(this.console === "sre" ? "sre" : "operator")
      .catch(() => null)
      .then((ticket) => this.openSocket(ticket));
    return this.opening;
  }

  private openSocket(ticket: string | null): Promise<WebSocket> {
    const path = `/chat/${encodeURIComponent(this.id ?? "new")}${ticket ? `?ticket=${encodeURIComponent(ticket)}` : ""}`;
    const ws = this.socket(`${toWs(this.voiceUrl)}${path}`);
    this.fresh = true;
    const opened = new Promise<WebSocket>((resolve, reject) => {
      ws.onopen = () => {
        ws.send(JSON.stringify(this.contextFrame())); // first frame: which console, and what is on screen
        this.ws = ws;
        this.log.info("chat.connected", { resume: !!this.id });
        resolve(ws);
      };
      ws.onerror = () => {
        this.opening = null;
        this.emitState("offline", "Could not reach MIVA's chat.");
        reject(new Error("Could not reach MIVA's chat."));
      };
    });
    ws.onmessage = (m) => this.onMessage(m.data);
    ws.onclose = () => {
      if (this.ws === ws) {
        this.ws = null;
        this.opening = null;
        this.closing?.(null);
        this.emitState("offline", "Chat disconnected.");
      }
    };
    return opened;
  }

  private onMessage(data: unknown): void {
    let msg: ChatInFrame;
    try {
      msg = JSON.parse(String(data)) as ChatInFrame;
    } catch {
      return; // ignore malformed frames
    }
    switch (msg.type) {
      case "conversation":
        this.id = msg.info.status === "closed" && this.closing ? null : msg.info.conversation_id;
        this.conv.emit(msg.info, this.fresh ? (msg.turns ?? []) : null);
        this.fresh = false;
        if (msg.info.status === "closed") this.closing?.(msg.info);
        break;
      case "state":
        this.emitState(msg.state === "thinking" ? "thinking" : "ready");
        break;
      case "transcript":
        if (msg.role !== "miva") break;
        if (msg.final) this.replies.emit({ role: "miva", text: msg.text });
        else this.partials.emit(msg.text); // the whole reply so far, streamed while MIVA writes it
        break;
      case "form":
        this.forms.emit(msg.form);
        break;
      case "ticket":
        this.tickets.emit(msg.outcome);
        break;
      case "approval":
        this.approvals.emit(msg.approval);
        break;
      case "approval_result":
        this.approvalResults.emit(msg);
        break;
    }
  }

  private emitState(s: ChatState, detail?: string) {
    this.states.emit(s, detail);
  }
}
