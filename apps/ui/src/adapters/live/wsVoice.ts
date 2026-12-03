/**
 * Push-to-talk with MIVA over the voice agent's WS /voice/{session} (console seat).
 *
 * Wire format (apps/voice-agent miva_voice/console; models in libs/contracts miva_contracts/voice.py):
 *   browser -> agent  binary: PCM16 LE mono at micSampleRate (16 kHz), ~20 ms frames
 *                     text:   VoiceOutFrame: context (first frame, and on every change), stop, confirm, form_edit
 *   agent -> browser  binary: PCM16 LE mono at speakerSampleRate (24 kHz), MIVA's voice
 *                     text:   VoiceInFrame: state, transcript, form (the ticket form filling in), ticket (result),
 *                             interrupted (the person spoke over MIVA: drop the audio still queued; barge-in)
 * The seat identity comes from the transport on the upgrade request, never from a frame.
 * Send / Cancel on the form card works with the mic off too: a short control-only socket carries the tap.
 */
import type {
  ChatTurn,
  FormField,
  PendingAction,
  ReportOutcome,
  TicketFormView,
  VoiceApprovalResult,
  VoiceInFrame,
  VoiceOutFrame,
} from "../../contracts";
import { toWs } from "../../config";
import type { Unsubscribe, VoiceContext, VoiceLink, VoiceState } from "../ports";
import { wsTicket } from "../../lib/session";

// AudioWorklet: downsample the mic to the target rate and emit Int16 frames.
const WORKLET = `
class Pcm16 extends AudioWorkletProcessor {
  constructor(o) { super(); this.ratio = sampleRate / o.processorOptions.rate; this.acc = []; this.pos = 0;
    this.frame = Math.round(o.processorOptions.rate / 50); }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0]; if (!ch) return true;
    for (; this.pos < ch.length; this.pos += this.ratio) this.acc.push(ch[Math.floor(this.pos)]);
    this.pos -= ch.length;
    while (this.acc.length >= this.frame) {
      const f = this.acc.splice(0, this.frame), out = new Int16Array(f.length);
      for (let i = 0; i < f.length; i++) { const s = Math.max(-1, Math.min(1, f[i])); out[i] = s < 0 ? s * 0x8000 : s * 0x7fff; }
      this.port.postMessage(out.buffer, [out.buffer]);
    }
    return true;
  }
}
registerProcessor('pcm16', Pcm16);`;

export class WsVoice implements VoiceLink {
  private stateCbs = new Set<(s: VoiceState, d?: string) => void>();
  private transcriptCbs = new Set<(t: ChatTurn, final: boolean) => void>();
  private formCbs = new Set<(f: TicketFormView) => void>();
  private ticketCbs = new Set<(o: ReportOutcome) => void>();
  private approvalCbs = new Set<(p: PendingAction) => void>();
  private approvalResultCbs = new Set<(r: VoiceApprovalResult) => void>();
  private ws: WebSocket | null = null;
  private ctx: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private playAt = 0;
  private playing = new Set<AudioBufferSourceNode>(); // scheduled, not finished: stopped on barge-in
  private context: VoiceContext | null = null;

  constructor(
    private readonly voiceUrl: string,
    private readonly sessionId: string,
    private readonly micRate: number,
    private readonly speakerRate: number,
  ) {}

  async start(): Promise<void> {
    this.emit("connecting");
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
      });
      this.ctx = new AudioContext();
      const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
      await this.ctx.audioWorklet.addModule(url);
      URL.revokeObjectURL(url);

      const ws = await this.open();
      this.ws = ws;
      ws.onmessage = (m) => this.onMessage(m.data);
      ws.onclose = () => this.teardown("idle");

      const node = new AudioWorkletNode(this.ctx, "pcm16", { processorOptions: { rate: this.micRate } });
      node.port.onmessage = (e) => ws.readyState === WebSocket.OPEN && ws.send(e.data as ArrayBuffer);
      this.ctx.createMediaStreamSource(this.stream).connect(node);
      this.emit("listening");
    } catch (err) {
      this.teardown("error", err instanceof Error ? err.message : "Microphone unavailable.");
    }
  }

  async stop(): Promise<void> {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify({ type: "stop" }));
    this.teardown("idle");
  }

  setContext(context: VoiceContext): void {
    this.context = context;
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(this.contextFrame()));
  }

  onForm(cb: (f: TicketFormView) => void): Unsubscribe {
    this.formCbs.add(cb);
    return () => this.formCbs.delete(cb);
  }

  onTicket(cb: (o: ReportOutcome) => void): Unsubscribe {
    this.ticketCbs.add(cb);
    return () => this.ticketCbs.delete(cb);
  }

  confirmTicket(accept: boolean): Promise<void> {
    return this.control({ type: "confirm", accept });
  }

  editForm(field: FormField, value: string): Promise<void> {
    return this.control({ type: "form_edit", field, value });
  }

  onApproval(cb: (p: PendingAction) => void): Unsubscribe {
    this.approvalCbs.add(cb);
    return () => this.approvalCbs.delete(cb);
  }

  onApprovalResult(cb: (r: VoiceApprovalResult) => void): Unsubscribe {
    this.approvalResultCbs.add(cb);
    return () => this.approvalResultCbs.delete(cb);
  }

  decideApproval(token: string, approved: boolean): Promise<void> {
    return this.control({ type: "approval_decision", token, approved });
  }

  private contextFrame(): VoiceOutFrame {
    return { type: "context", console: "operator", ...this.context };
  }

  /** Open the socket; the first frame always says which console and what is on screen. */
  private async open(): Promise<WebSocket> {
    const ticket = await wsTicket(this.context?.console === "sre" ? "sre" : "operator").catch(() => null);
    const q = ticket ? `?ticket=${encodeURIComponent(ticket)}` : "";
    const ws = new WebSocket(`${toWs(this.voiceUrl)}/voice/${encodeURIComponent(this.sessionId)}${q}`);
    ws.binaryType = "arraybuffer";
    await new Promise<void>((resolve, reject) => {
      ws.onopen = () => resolve();
      ws.onerror = () => reject(new Error("Could not reach the voice agent."));
    });
    ws.send(JSON.stringify(this.contextFrame()));
    return ws;
  }

  /** A tap on the form card. With the mic off, a control-only socket carries it and closes after the reply. */
  private async control(frame: VoiceOutFrame): Promise<void> {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(frame));
      return;
    }
    const ws = await this.open();
    await new Promise<void>((resolve) => {
      const done = () => {
        clearTimeout(timer);
        ws.close();
        resolve();
      };
      const timer = setTimeout(done, 30_000); // a ticket can take a few seconds (severity + duplicate check)
      ws.onmessage = (m) => {
        const kind = this.onMessage(m.data);
        const cancelled = kind === "form" && frame.type === "confirm" && !frame.accept;
        const decided = kind === "approval_result" && frame.type === "approval_decision";
        if (kind === "ticket" || cancelled || decided || (kind === "form" && frame.type === "form_edit")) done();
      };
      ws.onclose = () => done();
      ws.send(JSON.stringify(frame));
    });
  }

  onState(cb: (s: VoiceState, d?: string) => void): Unsubscribe {
    this.stateCbs.add(cb);
    return () => this.stateCbs.delete(cb);
  }

  onTranscript(cb: (t: ChatTurn, final: boolean) => void): Unsubscribe {
    this.transcriptCbs.add(cb);
    return () => this.transcriptCbs.delete(cb);
  }

  /** Handle one frame from the agent; returns its type (for the control socket). */
  private onMessage(data: unknown): VoiceInFrame["type"] | null {
    if (data instanceof ArrayBuffer) {
      this.play(data);
      return null;
    }
    try {
      const msg = JSON.parse(String(data)) as VoiceInFrame;
      if (msg.type === "interrupted") this.stopPlayback();
      if (msg.type === "state" && ["listening", "thinking", "speaking"].includes(msg.state)) this.emit(msg.state);
      if (msg.type === "transcript" && typeof msg.text === "string")
        this.transcriptCbs.forEach((cb) => cb({ role: msg.role === "miva" ? "miva" : "user", text: msg.text }, !!msg.final));
      if (msg.type === "form" && msg.form) this.formCbs.forEach((cb) => cb(msg.form));
      if (msg.type === "ticket" && msg.outcome) this.ticketCbs.forEach((cb) => cb(msg.outcome));
      if (msg.type === "approval" && msg.approval) this.approvalCbs.forEach((cb) => cb(msg.approval));
      if (msg.type === "approval_result") this.approvalResultCbs.forEach((cb) => cb(msg));
      return msg.type;
    } catch {
      return null; /* ignore malformed frames */
    }
  }

  /** Queue MIVA's PCM16 audio back to back. */
  private play(buf: ArrayBuffer): void {
    if (!this.ctx) return;
    const pcm = new Int16Array(buf);
    const audio = this.ctx.createBuffer(1, pcm.length, this.speakerRate);
    const ch = audio.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 0x8000;
    const src = this.ctx.createBufferSource();
    src.buffer = audio;
    src.connect(this.ctx.destination);
    this.playing.add(src);
    src.onended = () => this.playing.delete(src);
    this.playAt = Math.max(this.playAt, this.ctx.currentTime);
    src.start(this.playAt);
    this.playAt += audio.duration;
  }

  /** Barge-in: Live streams faster than real time, so most of a reply is already queued here. Drop all of it. */
  private stopPlayback(): void {
    for (const src of this.playing) {
      try {
        src.stop();
      } catch {
        /* already stopped */
      }
    }
    this.playing.clear();
    this.playAt = this.ctx?.currentTime ?? 0;
  }

  private teardown(state: VoiceState, detail?: string) {
    const ws = this.ws;
    this.ws = null;
    if (ws) {
      ws.onclose = null;
      ws.close();
    }
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    this.stopPlayback();
    void this.ctx?.close();
    this.ctx = null;
    this.playAt = 0;
    this.emit(state, detail);
  }

  private emit(s: VoiceState, detail?: string) {
    this.stateCbs.forEach((cb) => cb(s, detail));
  }
}
