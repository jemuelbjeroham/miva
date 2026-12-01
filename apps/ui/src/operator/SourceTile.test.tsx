import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { SourceState } from "../contracts";
import { SourceTile } from "./SourceTile";

const NOW = Date.parse("2026-12-02T10:00:00Z");
const base: SourceState = {
  id: "CH-04-A",
  channel: "CH-04",
  name: "Drama Four",
  side: "A",
  role: "playout",
  group: "Playout A",
  on_air: true,
  status: "ok",
  alarms: [],
  metrics: { loudness_lufs: -23, audio_dbfs: [-12, -12], lipsync_ms: 0, video_format: "1080i25", encoder: "ENC-04A", timecode: "10:00:00:00" },
  thumbnail_url: null,
  stream_url: "http://localhost:8001/live/CH-04-A/index.m3u8",
  updated_at: "2026-12-02T10:00:00Z",
};

describe("SourceTile", () => {
  it("plays the live stream, muted until the tile is selected", () => {
    const { container, rerender } = render(<SourceTile source={base} now={NOW} />);
    const video = container.querySelector("video")!;
    expect(video).not.toBeNull();
    expect(video.muted).toBe(true);
    rerender(<SourceTile source={base} now={NOW} selected />);
    expect(container.querySelector("video")!.muted).toBe(false);
  });

  it("shows a placeholder, not a stale picture, when the probe is offline", () => {
    const { container } = render(<SourceTile source={{ ...base, status: "idle" }} now={NOW} />);
    expect(container.querySelector("video")).toBeNull();
    expect(container.querySelector(".tile-noimg")).not.toBeNull();
  });

  it("names a macroblocking alarm on the badge", () => {
    const blocky = { ...base, status: "warning" as const, alarms: [{ kind: "macroblocking" as const, severity: "warning" as const, since: "2026-12-02T09:59:30Z", value: "37 CC errors/s", incident_id: null, miva_note: null }] };
    const { getByRole } = render(<SourceTile source={blocky} now={NOW} />);
    expect(getByRole("button").getAttribute("aria-label")).toContain("BLOCKY");
  });
});
