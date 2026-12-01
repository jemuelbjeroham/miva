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

  it("the operator wall follows the real multiviewer unless sample data is asked for", () => {
    expect(readConfig({}).operatorSource).toBe("live");
    expect(readConfig({ VITE_OPERATOR_SOURCE: "mock" }).operatorSource).toBe("mock");
  });
});
