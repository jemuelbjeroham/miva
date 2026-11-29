import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { MockSreData } from "../adapters/mock/mockAdapters";
import { AlertSound } from "../lib/alertSound";
import { AdaptersProvider } from "../state/adapters";
import { testAdapters } from "../testing/mockAdapters";
import { SrePage } from "./SrePage";

beforeEach(() => {
  sessionStorage.clear();
  Object.defineProperty(HTMLElement.prototype, "scrollTo", { value: () => {}, configurable: true });
});

function setup() {
  const adapters = testAdapters();
  render(
    <AdaptersProvider adapters={adapters}>
      <SrePage />
    </AdaptersProvider>,
  );
  return { adapters, sre: adapters.sre as MockSreData };
}

describe("critical alerts in the SRE console", () => {
  it("glows red with an Acknowledge banner and tells the backend when acknowledged", async () => {
    const { adapters, sre } = setup();
    await screen.findByRole("region", { name: "Live bridges" });
    expect(screen.queryByTestId("alert-glow")).toBeNull();
    act(() => sre.raiseAlert("critical"));
    const banner = screen.getByRole("alert", { name: "Incident alert" });
    expect(within(banner).getByText("SEV1")).toBeTruthy();
    expect(within(banner).getByText("CH-04 Sports")).toBeTruthy();
    expect(screen.getByTestId("alert-glow").className).toContain("alert-glow-critical");
    expect(within(banner).getByRole("button", { name: "Enable alert sound" })).toBeTruthy();
    await userEvent.click(within(banner).getByRole("button", { name: "Acknowledge" }));
    expect(screen.queryByRole("alert", { name: "Incident alert" })).toBeNull();
    expect(screen.queryByTestId("alert-glow")).toBeNull();
    await waitFor(() => expect(sre.acknowledged).toEqual(["INC-2041"]));
    expect(adapters.logs.events()).toEqual(expect.arrayContaining(["alert.received", "alert.acknowledged"]));
  });

  it("a warning glows amber and asks for no sound", async () => {
    const { sre } = setup();
    await screen.findByRole("region", { name: "Live bridges" });
    act(() => sre.raiseAlert("warning"));
    expect(screen.getByTestId("alert-glow").className).toContain("alert-glow-warning");
    const banner = screen.getByRole("alert", { name: "Incident alert" });
    expect(within(banner).getByText("SEV2")).toBeTruthy();
    expect(within(banner).queryByRole("button", { name: "Enable alert sound" })).toBeNull();
  });

  it("the same incident alerting twice shows once; a second incident adds '+1 more'", async () => {
    const { sre } = setup();
    await screen.findByRole("region", { name: "Live bridges" });
    act(() => {
      sre.raiseAlert("critical");
      sre.raiseAlert("critical");
    });
    expect(screen.queryByText(/more$/)).toBeNull();
    act(() => sre.raiseAlert("warning"));
    expect(screen.getByText("+1 more")).toBeTruthy();
    expect(screen.getByTestId("alert-glow").className).toContain("alert-glow-critical"); // worst wins
  });
});

describe("AlertSound", () => {
  function fakeCtx() {
    const started: number[] = [];
    const param = () => ({ setValueAtTime: vi.fn(), exponentialRampToValueAtTime: vi.fn() });
    const ctx = {
      state: "suspended" as AudioContextState,
      currentTime: 0,
      destination: {},
      resume: vi.fn(async () => {
        ctx.state = "running";
      }),
      createOscillator: () => ({ type: "", frequency: param(), connect: (g: unknown) => g, start: (t: number) => started.push(t), stop: vi.fn() }),
      createGain: () => ({ gain: param(), connect: (d: unknown) => d }),
    };
    return { ctx, started };
  }

  it("plays only after unlock, repeats until stopped", async () => {
    vi.useFakeTimers();
    const { ctx, started } = fakeCtx();
    const s = new AlertSound(() => ctx as unknown as AudioContext, 1000);
    s.start();
    expect(started).toEqual([]); // not unlocked: browsers would block it anyway
    expect(await s.unlock()).toBe(true);
    s.start();
    expect(started).toHaveLength(2); // two tones
    vi.advanceTimersByTime(2000);
    expect(started).toHaveLength(6);
    s.stop();
    vi.advanceTimersByTime(3000);
    expect(started).toHaveLength(6);
    vi.useRealTimers();
  });

  it("reports when the browser has no audio", async () => {
    expect(await new AlertSound(() => null).unlock()).toBe(false);
  });
});
