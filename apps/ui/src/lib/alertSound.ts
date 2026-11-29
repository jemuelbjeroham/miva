/**
 * The critical-alert chime: a soft two-tone repeated until someone acknowledges. Synthesised with Web Audio
 * (no audio file). Browsers only allow sound after the person has clicked the page, so the console asks once
 * per session ("Enable alert sound") and `unlock()` runs inside that click.
 */
type Ctx = Pick<AudioContext, "state" | "resume" | "currentTime" | "destination" | "createOscillator" | "createGain">;

export class AlertSound {
  private ctx: Ctx | null = null;
  private timer: ReturnType<typeof setInterval> | null = null;

  constructor(
    private readonly make: () => Ctx | null = () => (typeof AudioContext !== "undefined" ? new AudioContext() : null),
    private readonly everyMs = 2500,
  ) {}

  get ready(): boolean {
    return this.ctx?.state === "running";
  }

  get playing(): boolean {
    return this.timer !== null;
  }

  /** Call from a click handler. Resolves true when sound can play. */
  async unlock(): Promise<boolean> {
    try {
      this.ctx ??= this.make();
      if (!this.ctx) return false;
      if (this.ctx.state === "suspended") await this.ctx.resume();
      return this.ctx.state === "running";
    } catch {
      return false;
    }
  }

  start() {
    if (this.timer || !this.ready) return;
    this.chime();
    this.timer = setInterval(() => this.chime(), this.everyMs);
  }

  stop() {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }

  private chime() {
    const ctx = this.ctx;
    if (!ctx || ctx.state !== "running") return;
    const t0 = ctx.currentTime;
    [880, 660].forEach((hz, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      const t = t0 + i * 0.22;
      osc.type = "sine";
      osc.frequency.setValueAtTime(hz, t);
      gain.gain.setValueAtTime(0.0001, t);
      gain.gain.exponentialRampToValueAtTime(0.16, t + 0.03);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.32);
      osc.connect(gain).connect(ctx.destination);
      osc.start(t);
      osc.stop(t + 0.34);
    });
  }
}
