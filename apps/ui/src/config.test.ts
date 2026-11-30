import { describe, expect, it } from "vitest";
import { readConfig } from "./config";

describe("readConfig", () => {
  it("talk always uses the real voice agent, even on sample data", () => {
    expect(readConfig({}).voiceSource).toBe("live");
    expect(readConfig({ VITE_DATA_SOURCE: "live" }).voiceSource).toBe("live");
  });

  it("uses the scripted voice only when asked for", () => {
    expect(readConfig({ VITE_VOICE_SOURCE: "mock" }).voiceSource).toBe("mock");
  });
});
