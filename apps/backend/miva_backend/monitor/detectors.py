"""Deterministic detectors (no LLM): cheap, fast, predictable. One pure function per pattern, unit-tested."""

from collections.abc import Callable

from miva_contracts import LogEvent, Signal

Detector = Callable[[list[LogEvent]], Signal | None]


def asset_duration_mismatch(window: list[LogEvent]) -> Signal | None:
    for e in window:
        if e.system == "playout" and e.attrs.get("duration_delta_s", 0) > 30:
            return Signal(
                detector="asset_duration_mismatch",
                channel=e.channel,
                summary=f"{e.channel} side {e.side}: asset shorter than scheduled",
                evidence=[e],
            )
    return None


# TODO(day1): source_loss, audio_silence, probe_disagreement (probe says black but source healthy), probe_offline

DETECTORS: list[Detector] = [asset_duration_mismatch]


def run_detectors(window: list[LogEvent]) -> list[Signal]:
    return [s for d in DETECTORS if (s := d(window)) is not None]
