import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { PhoneControls } from "../../contracts";
import { MockPhoneControls } from "../../adapters/mock/mockPhoneControls";
import { AdaptersProvider } from "../../state/adapters";
import { keepKnownAutoAnswer, usePhoneControls } from "../../state/hooks";
import { testAdapters } from "../../testing/mockAdapters";
import { PhoneControlsWidget } from "./phoneControls";

function Live() {
  return <PhoneControlsWidget {...usePhoneControls(60_000)} />;
}

function renderLive(controls = new MockPhoneControls(Date.now, 0)) {
  render(
    <AdaptersProvider adapters={testAdapters({ phoneControls: controls })}>
      <Live />
    </AdaptersProvider>,
  );
  return controls;
}

const STATIC = { error: "", pending: null, bluetooth: async () => {}, setAutoAnswer: async () => {} } as const;

describe("phone controls", () => {
  it("shows which phone it is connected to and that calls are ready", async () => {
    renderLive();
    expect(await screen.findByText("Sample Phone")).toBeTruthy();
    expect(screen.getByText("Calls ready")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Connect Bluetooth" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("disconnects only after a confirmation, then connects again", async () => {
    renderLive();
    fireEvent.click(await screen.findByRole("button", { name: "Disconnect Bluetooth" }));
    expect(screen.getByText(/No calls can be placed or answered/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Keep connected" }));
    expect(screen.getByText("Sample Phone")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Disconnect Bluetooth" }));
    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    expect(await screen.findByText("Not connected")).toBeTruthy();
    expect(screen.getByText(/Paired with a phone: connect/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Connect Bluetooth" }));
    expect(await screen.findByText("Sample Phone")).toBeTruthy();
  });

  it("flips auto-answer and says who changed it", async () => {
    renderLive();
    const sw = await screen.findByRole("switch", { name: /Auto-answer/ });
    expect(sw.getAttribute("aria-checked")).toBe("true");
    fireEvent.click(sw);
    await waitFor(() => expect(screen.getByRole("switch").getAttribute("aria-checked")).toBe("false"));
    expect(screen.getByText(/incoming calls ring for you/)).toBeTruthy();
    expect(screen.getByText(/Turned off by you/)).toBeTruthy();
  });

  it("says when a part cannot be reached instead of guessing, and shows a phone's name only as text", () => {
    const controls: PhoneControls = {
      bluetooth: { paired: true, connected: true, phone_name: "<img src=x onerror=alert(1)>", telephony: false },
      bluetooth_error: null,
      auto_answer: null,
      auto_answer_error: "miva-wss is unreachable (ConnectError)",
      detail: null,
    };
    const { container } = render(<PhoneControlsWidget {...STATIC} controls={controls} />);
    expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeTruthy();
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(/Calls not ready yet/)).toBeTruthy();
    expect(screen.getByText(/Can't reach MIVA's call service/)).toBeTruthy();
    expect((screen.getByRole("switch") as HTMLButtonElement).disabled).toBe(true);
    const down = { ...controls, bluetooth: null, bluetooth_error: "the MCP server is unreachable (ConnectError)" };
    render(<PhoneControlsWidget {...STATIC} controls={down} />);
    expect(screen.getByText(/Can't reach the phone edge/)).toBeTruthy();
  });

  it("a failed check keeps the last confirmed switch, marked unconfirmed and locked, never shown as off", () => {
    const on: PhoneControls = {
      bluetooth: null,
      bluetooth_error: null,
      auto_answer: { enabled: true, by: "asha", at: null },
      auto_answer_error: null,
      detail: null,
    };
    const failed = { ...on, auto_answer: null, auto_answer_error: "miva-wss is unreachable (RemoteProtocolError)" };
    const shown = keepKnownAutoAnswer(on, failed);
    expect(shown.auto_answer?.enabled).toBe(true);
    expect(keepKnownAutoAnswer(null, failed).auto_answer).toBeNull(); // nothing confirmed yet: unknown, not off
    expect(keepKnownAutoAnswer(shown, on).auto_answer_error).toBeNull(); // the next good check clears it
    render(<PhoneControlsWidget {...STATIC} controls={shown} />);
    const sw = screen.getByRole("switch") as HTMLButtonElement;
    expect(sw.getAttribute("aria-checked")).toBe("true");
    expect(sw.disabled).toBe(true);
    expect(screen.getByText(/Last confirmed on; can't reach MIVA's call service right now/)).toBeTruthy();
  });
});
