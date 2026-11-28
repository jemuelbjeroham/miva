"""Fault catalogue. Each fault maps to one fault domain so the Router can be evaluated."""

from enum import StrEnum


class FaultType(StrEnum):
    ASSET_TRUNCATED_SIDE_B = "asset_truncated_side_b"  # playout
    ASSET_CORRUPT_BOTH = "asset_corrupt_both"  # playout, escalation path
    SOURCE_FEED_LOSS = "source_feed_loss"  # source
    SOURCE_AUDIO_SILENCE = "source_audio_silence"  # source
    PROBE_FALSE_BLACK = "probe_false_black"  # monitoring (probe reports black, feed is fine)
    PROBE_OFFLINE = "probe_offline"  # monitoring


FAULT_DOMAIN = {
    FaultType.ASSET_TRUNCATED_SIDE_B: "playout",
    FaultType.ASSET_CORRUPT_BOTH: "playout",
    FaultType.SOURCE_FEED_LOSS: "source",
    FaultType.SOURCE_AUDIO_SILENCE: "source",
    FaultType.PROBE_FALSE_BLACK: "monitoring",
    FaultType.PROBE_OFFLINE: "monitoring",
}


def inject(fault: FaultType, channel: str) -> dict:
    # TODO(day1): mutate simulator state and start emitting the matching log pattern
    return {"injected": fault, "channel": channel, "domain": FAULT_DOMAIN[fault]}
