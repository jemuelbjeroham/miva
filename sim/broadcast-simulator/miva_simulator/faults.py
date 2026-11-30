"""Fault catalogue + the estate's state. Each fault maps to one fault domain so routing can be evaluated.

Deliberately tiny (to be grown later): an `Estate` of channels with A/B sides and a set of active faults that
change what `readings()` reports. The emitter turns readings into logs; `/health` serves health samples.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from miva_contracts import HealthSample, LogEvent, Side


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

CHANNELS = ["CH-01", "CH-02", "CH-04", "CH-07"]

# Simulated pods: one per (system, channel, side). A restart clears the faults of that system's domain.
POD_SYSTEMS = {"playout": "playout", "source": "source", "probe": "monitoring", "encoder": "source"}


@dataclass
class Estate:
    channels: list[str] = field(default_factory=lambda: list(CHANNELS))
    faults: dict[str, set[FaultType]] = field(default_factory=dict)
    restarts: dict[str, int] = field(default_factory=dict)

    def inject(self, fault: FaultType, channel: str) -> dict:
        if channel not in self.channels:
            raise KeyError(channel)
        self.faults.setdefault(channel, set()).add(fault)
        return {"injected": fault, "channel": channel, "domain": FAULT_DOMAIN[fault]}

    def clear(self, channel: str | None = None) -> None:
        if channel is None:
            self.faults.clear()
        else:
            self.faults.pop(channel, None)

    def readings(self) -> list[LogEvent]:
        """One round of logs: playout, source and probe per channel and side. Side A is on air."""
        out: list[LogEvent] = []
        for ch in self.channels:
            f = self.faults.get(ch, set())
            for side in (Side.A, Side.B):
                on_air = side == Side.A
                truncated = (FaultType.ASSET_TRUNCATED_SIDE_B in f and side == Side.B) or (
                    FaultType.ASSET_CORRUPT_BOTH in f
                )
                out.append(
                    LogEvent(
                        system="playout",
                        channel=ch,
                        side=side,
                        level="ERROR" if truncated and FaultType.ASSET_CORRUPT_BOTH in f else "INFO",
                        message="next asset cued" if not truncated else "next asset duration below slot",
                        attrs={"on_air": on_air, "duration_delta_s": 1080 if truncated else 0, "next_in_min": 25},
                    )
                )
                lost = FaultType.SOURCE_FEED_LOSS in f and on_air
                silent = FaultType.SOURCE_AUDIO_SILENCE in f and on_air
                out.append(
                    LogEvent(
                        system="source",
                        channel=ch,
                        side=side,
                        level="ERROR" if lost else ("WARN" if silent else "INFO"),
                        message="input signal lost" if lost else "input ok",
                        attrs={
                            "on_air": on_air,
                            "signal": "lost" if lost else "ok",
                            "audio_dbfs": -90 if silent or lost else -18,
                        },
                    )
                )
                if FaultType.PROBE_OFFLINE in f and on_air:
                    continue
                black = (FaultType.PROBE_FALSE_BLACK in f or lost) and on_air
                out.append(
                    LogEvent(
                        system="probe",
                        channel=ch,
                        side=side,
                        level="WARN" if black else "INFO",
                        message="black detected" if black else "picture ok",
                        attrs={"on_air": on_air, "black": black},
                    )
                )
        return out

    def pods(self, channel: str | None = None, system: str | None = None) -> list[dict]:
        """Simulated pods with a status derived from the active faults (and a restart counter)."""
        out = []
        for ch in self.channels:
            if channel and ch != channel:
                continue
            domains = {FAULT_DOMAIN[f] for f in self.faults.get(ch, set())}
            for sys_name, domain in POD_SYSTEMS.items():
                if system and sys_name != system:
                    continue
                for side in (Side.A, Side.B):
                    name = f"{sys_name}-{ch.lower()}-{side.value.lower()}"
                    out.append(
                        {
                            "pod": name,
                            "channel": ch,
                            "system": sys_name,
                            "side": side.value,
                            "on_air": side == Side.A,
                            "status": "degraded" if domain in domains else "running",
                            "restarts": self.restarts.get(name, 0),
                        }
                    )
        return out

    def restart(self, channel: str, system: str) -> dict:
        """Restart a system's pods on a channel: clears that domain's faults on the channel."""
        if channel not in self.channels:
            raise KeyError(channel)
        if system not in POD_SYSTEMS:
            raise ValueError(system)
        domain = POD_SYSTEMS[system]
        active = self.faults.get(channel, set())
        cleared = sorted(f.value for f in active if FAULT_DOMAIN[f] == domain)
        self.faults[channel] = {f for f in active if FAULT_DOMAIN[f] != domain}
        for side in ("a", "b"):
            name = f"{system}-{channel.lower()}-{side}"
            self.restarts[name] = self.restarts.get(name, 0) + 1
        return {"channel": channel, "system": system, "restarted": True, "cleared_faults": cleared}

    def health(self) -> list[HealthSample]:
        out = []
        for ch in self.channels:
            f = self.faults.get(ch, set())
            for side in (Side.A, Side.B):
                down = FaultType.SOURCE_FEED_LOSS in f and side == Side.A
                out.append(
                    HealthSample(
                        system="encoder",
                        channel=ch,
                        side=side,
                        status="down" if down else "ok",
                        metrics={"bitrate_mbps": 0.0 if down else 12.0, "on_air": side == Side.A},
                    )
                )
        return out
