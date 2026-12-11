/** Sample phone controls (no backend): a paired phone with a made-up name; the buttons and the switch act locally. */
import type { PhoneControls } from "../../contracts";
import type { PhoneControlsPort } from "../ports";

export class MockPhoneControls implements PhoneControlsPort {
  private s: PhoneControls = {
    bluetooth: { paired: true, connected: true, phone_name: "Sample Phone", telephony: true },
    bluetooth_error: null,
    auto_answer: { enabled: true, by: null, at: null },
    auto_answer_error: null,
    detail: null,
  };

  constructor(
    private readonly now: () => number = Date.now,
    private readonly delayMs = 400,
  ) {}

  private async later(): Promise<void> {
    if (this.delayMs > 0) await new Promise((r) => setTimeout(r, this.delayMs));
  }

  async state(): Promise<PhoneControls> {
    return { ...this.s, detail: null };
  }

  async bluetooth(action: "connect" | "disconnect"): Promise<PhoneControls> {
    await this.later();
    const on = action === "connect";
    this.s = {
      ...this.s,
      bluetooth: { paired: true, connected: on, phone_name: on ? "Sample Phone" : null, telephony: on },
      detail: on ? "connected" : "disconnected",
    };
    return this.s;
  }

  async autoAnswer(enabled: boolean): Promise<PhoneControls> {
    await this.later();
    const at = new Date(this.now()).toISOString();
    this.s = { ...this.s, auto_answer: { enabled, by: "you", at }, detail: `auto-answer ${enabled ? "on" : "off"}` };
    return this.s;
  }
}
