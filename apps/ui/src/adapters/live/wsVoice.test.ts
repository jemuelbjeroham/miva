import { describe, expect, it } from "vitest";
import { WsVoice } from "./wsVoice";

/** A minimal AudioContext: records the sources MIVA's audio is scheduled on. */
class FakeSource {
  buffer: unknown = null;
  onended: (() => void) | null = null;
  started: number | null = null;
  stopped = false;
  connect() {}
  start(at: number) {
    this.started = at;
  }
  stop() {
    this.stopped = true;
  }
}
class FakeCtx {
  currentTime = 1;
  destination = {};
  sources: FakeSource[] = [];
  createBuffer(_ch: number, length: number, rate: number) {
    return { duration: length / rate, getChannelData: () => new Float32Array(length) };
  }
  createBufferSource() {
    const s = new FakeSource();
    this.sources.push(s);
    return s;
  }
}

describe("WsVoice barge-in", () => {
  it("drops the audio still queued when the agent says MIVA was interrupted", () => {
    const voice = new WsVoice("http://voice", "sess", 16000, 24000);
    const ctx = new FakeCtx();
    const v = voice as unknown as { ctx: FakeCtx; onMessage(d: unknown): string | null; playAt: number };
    v.ctx = ctx;
    v.onMessage(new Int16Array(24000).buffer); // 1 s of speech
    v.onMessage(new Int16Array(24000).buffer); // queued right after it
    expect(ctx.sources.map((s) => s.started)).toEqual([1, 2]);
    expect(v.onMessage(JSON.stringify({ type: "interrupted" }))).toBe("interrupted");
    expect(ctx.sources.every((s) => s.stopped)).toBe(true);
    ctx.currentTime = 1.2;
    v.onMessage(new Int16Array(2400).buffer); // MIVA's next answer starts now, not after the dropped audio
    expect(ctx.sources[2].started).toBe(1.2);
    expect(ctx.sources[2].stopped).toBe(false);
  });
});
