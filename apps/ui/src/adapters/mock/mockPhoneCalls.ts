/**
 * Sample phone calls (no backend): an incoming call where the caller asks for the owner, live transcript turns, and
 * an earlier outgoing call with its summary. Fictional people and numbers. Take / Busy are answered locally.
 */
import type { CallDeskResult, PhoneCallFrame, PhoneCallView, PhoneTranscriptLine } from "../../contracts";
import type { LinkStatus, PhoneCallsPort, Unsubscribe } from "../ports";

export class MockPhoneCalls implements PhoneCallsPort {
  private subs = new Set<(f: PhoneCallFrame) => void>();
  private calls = new Map<string, PhoneCallView>();

  constructor(
    private readonly now: () => number = Date.now,
    private readonly stepMs = 1500,
  ) {}

  private iso(offsetS: number): string {
    return new Date(this.now() + offsetS * 1000).toISOString();
  }

  private script(): PhoneCallFrame[] {
    const earlier: PhoneCallView = {
      session_id: "PCA-0a1b2c3d4e5f", subject: "call/c-1a2b3c4d5e6f", direction: "outgoing", party: "Sam Okafor",
      status: "ended", started_at: this.iso(-3600), ended_at: this.iso(-3540),
      purpose: "Tell Sam I won't be available for the shift today.", owner_request: null, owner_reply: null,
      messages: [], summary: "MIVA told Sam that the engineer is not available for today's shift; Sam will cover.",
      end_reason: "miva ended the call", report: null,
    };
    const live: PhoneCallView = {
      session_id: "PCA-9f8e7d6c5b4a", subject: "call/c-9f8e7d6c5b4a", direction: "incoming", party: "Asha Rao",
      status: "talking", started_at: this.iso(-20), ended_at: null, purpose: null, owner_request: null,
      owner_reply: null, messages: [], summary: null, end_reason: null,
      report: {
        form: "example_report", title: "Example report", submitted: false, fields: [
          { id: "caller_name", label: "Caller name", value: "Asha Rao", required: true, unclear: null },
          { id: "site", label: "Site", value: null, required: true, unclear: null },
          { id: "since", label: "Since when", value: "about 10 minutes ago", required: false, unclear: null },
        ],
      },
    };
    const line = (turn: number, speaker: "caller" | "miva", text: string): PhoneCallFrame => ({
      type: "line", call: null,
      line: { session_id: live.session_id, turn, speaker, text, at: this.iso(-20 + turn * 4), final: true } as PhoneTranscriptLine,
    });
    return [
      { type: "call", call: earlier, line: null },
      { type: "call", call: live, line: null },
      line(0, "miva", "Hello?"),
      line(1, "caller", "Hi, this is Asha from the NOC. Is Jemuel around? It's about tonight's roster."),
      line(2, "miva", "Please hold on for a moment, I'll check."),
      { type: "call", call: { ...live, status: "waiting_owner", owner_request: "Asha from the NOC, about tonight's roster" }, line: null },
    ];
  }

  subscribe(onFrame: (frame: PhoneCallFrame) => void, onStatus?: (s: LinkStatus) => void): Unsubscribe {
    this.subs.add(onFrame);
    onStatus?.("live");
    const frames = this.script();
    const timers: ReturnType<typeof setTimeout>[] = [];
    frames.forEach((f, i) => {
      const emit = () => {
        if (f.call) this.calls.set(f.call.session_id, f.call);
        onFrame(f);
      };
      if (this.stepMs <= 0) emit();
      else timers.push(setTimeout(emit, i * this.stepMs));
    });
    return () => {
      timers.forEach(clearTimeout);
      this.subs.delete(onFrame);
    };
  }

  async reply(sessionId: string, decision: "take" | "busy"): Promise<CallDeskResult> {
    const c = this.calls.get(sessionId);
    if (!c || c.status === "ended") return { ok: false, detail: "that call has ended" };
    const next: PhoneCallView = { ...c, owner_reply: decision, status: decision === "take" ? "owner_taking" : "talking" };
    this.calls.set(sessionId, next);
    this.subs.forEach((s) => s({ type: "call", call: next, line: null }));
    return { ok: true, detail: decision };
  }
}
