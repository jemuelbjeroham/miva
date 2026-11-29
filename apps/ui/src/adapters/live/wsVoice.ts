/**
 * Push-to-talk with MIVA over the voice agent's WS /voice/{session} (console seat).
 *
 * Wire format (to be implemented by apps/voice-agent; see apps/ui/README.md):
 *   browser -> agent  binary: PCM16 LE mono at micSampleRate (16 kHz), ~20 ms frames
 *                     text:   {"type":"stop"}  (end of turn / mic released)
 *                             {"type":"context","console":"operator","source_id":"CH-04-A"}  (what they look at)
 *   agent -> browser  binary: PCM16 LE mono at speakerSampleRate (24 kHz), MIVA's voice
 *                     text:   {"type":"state","state":"listening|thinking|speaking"}
 *                             {"type":"transcript","role":"user|miva","text":"...","final":true}
 * The seat identity comes from the session cookie on the upgrade request, never from a frame.
 */
import type { ChatContext, ChatTurn } from "../../contracts";
import { toWs } from "../../config";
import type { Unsubscribe, VoiceLink, VoiceState } from "../ports";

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
  private ws: WebSocket | null = null;
  private ctx: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private playAt = 0;
  private context: ChatContext | null = null;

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

      const ws = new WebSocket(`${toWs(this.voiceUrl)}/voice/${encodeURIComponent(this.sessionId)}`);
      ws.binaryType = "arraybuffer";
      this.ws = ws;
      await new Promise<void>((resolve, reject) => {
        ws.onopen = () => resolve();
        ws.onerror = () => reject(new Error("Could not reach the voice agent."));
      });
      ws.onmessage = (m) => this.onMessage(m.data);
      if (this.context) ws.send(JSON.stringify({ type: "context", ...this.context }));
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

  setContext(context: ChatContext): void {
    this.context = context;
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify({ type: "context", ...context }));
  }

  onState(cb: (s: VoiceState, d?: string) => void): Unsubscribe {
    this.stateCbs.add(cb);
    return () => this.stateCbs.delete(cb);
  }

  onTranscript(cb: (t: ChatTurn, final: boolean) => void): Unsubscribe {
    this.transcriptCbs.add(cb);
    return () => this.transcriptCbs.delete(cb);
  }

  private onMessage(data: unknown) {
    if (data instanceof ArrayBuffer) return this.play(data);
    try {
      const msg = JSON.parse(String(data));
      if (msg.type === "state" && ["listening", "thinking", "speaking"].includes(msg.state)) this.emit(msg.state);
      if (msg.type === "transcript" && typeof msg.text === "string")
        this.transcriptCbs.forEach((cb) => cb({ role: msg.role === "miva" ? "miva" : "user", text: msg.text }, !!msg.final));
    } catch {
      /* ignore malformed frames */
    }
  }

  /** Queue MIVA's PCM16 audio back to back. */
  private play(buf: ArrayBuffer) {
    if (!this.ctx) return;
    const pcm = new Int16Array(buf);
    const audio = this.ctx.createBuffer(1, pcm.length, this.speakerRate);
    const ch = audio.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 0x8000;
    const src = this.ctx.createBufferSource();
    src.buffer = audio;
    src.connect(this.ctx.destination);
    this.playAt = Math.max(this.playAt, this.ctx.currentTime);
    src.start(this.playAt);
    this.playAt += audio.duration;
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
    void this.ctx?.close();
    this.ctx = null;
    this.playAt = 0;
    this.emit(state, detail);
  }

  private emit(s: VoiceState, detail?: string) {
    this.stateCbs.forEach((cb) => cb(s, detail));
  }
}
