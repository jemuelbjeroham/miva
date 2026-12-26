"""What the active faults do to each multiviewer source's picture and sound (pure: estate + faults + time).

A fault anywhere in a source's chain (its path's components, plus a shared contribution link upstream) impairs
that source. The renderer turns `Impairments` into real picture / sound changes; the probes then measure them.
Probe faults are not impairments: the picture is fine, the probe is wrong (probes.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .estate import Tile
from .faults import FaultBook

# a component that is gone (crashed pod, lost carrier): nothing comes out of the path at all
DOWN_KINDS = frozenset({"encoder_crash", "playout_crash", "link_loss", "source_feed_loss"})
PIXELATE = 8  # encoder_degraded: picture down-scaled 8x then blown up again: blocks, as a starved encoder makes


@dataclass(frozen=True)
class Impairments:
    black: bool = False
    silent: bool = False
    no_signal: bool = False  # nothing at all (crash, link lost): black + silence, and probes say "no signal"
    pixelate: int = 1  # 1 = clean
    audio_delay_ms: float = 0.0  # + = audio late
    gain_db: float = 0.0
    bitrate_mbps: float = 12.0
    cc_errors: int = 0  # transport-stream continuity errors per reading


CLEAN = Impairments()


def lipsync_offset_ms(params: dict[str, float], started: datetime, now: datetime) -> float:
    target, ramp = params.get("target_ms", 160.0), max(params.get("ramp_s", 40.0), 0.0)
    if ramp == 0:
        return target
    frac = min(max((now - started).total_seconds() / ramp, 0.0), 1.0)
    return round(target * frac, 1)


def impairments(tile: Tile, faults: FaultBook, now: datetime) -> Impairments:
    k = faults.kinds_on(tile.chain)
    if not k:
        return CLEAN
    no_signal = any(x in k for x in DOWN_KINDS)
    black = no_signal or "playout_black" in k
    silent = black or "audio_mute" in k or "source_silence" in k
    drift = k.get("lipsync_drift")
    loud = k.get("loud_ad")
    degraded = "encoder_degraded" in k
    return Impairments(
        black=black,
        silent=silent,
        no_signal=no_signal,
        pixelate=PIXELATE if degraded and not black else 1,
        audio_delay_ms=lipsync_offset_ms(drift.params, drift.started_at, now) if drift else 0.0,
        gain_db=loud.params.get("gain_db", 12.0) if loud else 0.0,
        bitrate_mbps=0.0 if no_signal else (1.1 if degraded else 12.0),
        cc_errors=37 if degraded else 0,
    )
