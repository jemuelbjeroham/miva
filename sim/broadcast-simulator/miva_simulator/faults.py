"""Faults on components: inject, list, clear, and what a restart clears.

A fault sits on ONE component (encoder-ch04-a, link-1, probe-ch02-a). What it does to the picture and the sound
of every source downstream is model.py's job; what the probes then report is probes.py's.

The earlier catalogue (per channel: asset_truncated_side_b, source_feed_loss, ...) still works through
`LEGACY`, so detector rules, scenario evals and old scripts keep their names.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from datetime import UTC, datetime

from miva_contracts.estate import Fault, FaultKind, FaultRequest, RestartResult

from .estate import Estate, component_id

# kind -> the component type it breaks
SYSTEM_OF: dict[str, str] = {
    "encoder_degraded": "encoder",
    "encoder_crash": "encoder",
    "playout_black": "playout",
    "playout_crash": "playout",
    "lipsync_drift": "frame_sync",
    "audio_mute": "audio",
    "probe_false_freeze": "probe",
    "asset_truncated": "playout",
    "asset_corrupt": "playout",
    "source_feed_loss": "source",
    "source_silence": "source",
    "probe_false_black": "probe",
    "probe_offline": "probe",
    "link_loss": "link",
    "loud_ad": "playout",
}

# fault domain (policies/routing.yaml): which team owns the broken thing
DOMAIN: dict[str, str] = {
    "source": "source",
    "link": "source",
    "playout": "playout",
    "frame_sync": "playout",
    "audio": "playout",
    "encoder": "playout",
    "probe": "monitoring",
}

DEFAULT_PARAMS: dict[str, dict[str, float]] = {
    "lipsync_drift": {"target_ms": 160.0, "ramp_s": 40.0},
    "loud_ad": {"gain_db": 12.0},
}

ALWAYS_BOTH_SIDES = {"asset_corrupt"}

# the earlier per-channel catalogue -> (kind, side)
LEGACY: dict[str, tuple[FaultKind, str | None]] = {
    "asset_truncated_side_b": ("asset_truncated", "B"),
    "asset_corrupt_both": ("asset_corrupt", None),
    "source_feed_loss": ("source_feed_loss", "A"),
    "source_audio_silence": ("source_silence", "A"),
    "probe_false_black": ("probe_false_black", "A"),
    "probe_offline": ("probe_offline", "A"),
}


class FaultError(ValueError):
    pass


class FaultBook:
    def __init__(self, estate: Estate, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.estate, self.clock = estate, clock
        self.active: dict[str, Fault] = {}
        self.restarts: dict[str, int] = {}
        self._ids = itertools.count(1)

    # ------------------------------------------------------------------ inject / clear
    def targets(self, req: FaultRequest) -> list[str]:
        system = SYSTEM_OF[req.kind]
        est = self.estate
        if req.channel in est.contributions:  # LINK-1 (a link) or STU-1 (a studio source): one component + a probe
            own = "link" if est.contributions[req.channel] == "contribution" else "source"
            if system == "probe":
                return [component_id("probe", req.channel, None)]
            if system not in ("link", "source"):
                raise FaultError(f"{req.kind} breaks a channel path; {req.channel} is a contribution source")
            return [component_id(own, req.channel, None)]
        if req.channel not in est.channels:
            raise FaultError(f"unknown channel {req.channel}")
        if system == "link":
            link = est.inputs.get(req.channel)
            if not link:
                raise FaultError(f"{req.channel} takes no contribution link")
            return [component_id("link", link, None)]
        sides = ("A", "B") if req.side is None or req.kind in ALWAYS_BOTH_SIDES else (req.side,)
        return [component_id(system, req.channel, s) for s in sides]

    def inject(self, req: FaultRequest) -> list[Fault]:
        out = []
        params = {**DEFAULT_PARAMS.get(req.kind, {}), **req.params}
        for cid in self.targets(req):
            comp = self.estate.components[cid]
            for fid, f in list(self.active.items()):  # one fault of a kind per component: the new one replaces it
                if f.component_id == cid and f.kind == req.kind:
                    del self.active[fid]
            f = Fault(
                id=f"F-{next(self._ids):04d}",
                kind=req.kind,
                component_id=cid,
                system=comp.system,  # type: ignore[arg-type]
                channel=comp.channel,
                side=comp.side,  # type: ignore[arg-type]
                params=params,
                started_at=self.clock(),
                note=req.note,
            )
            self.active[f.id] = f
            out.append(f)
        return out

    def inject_legacy(self, name: str, channel: str) -> list[Fault]:
        if name not in LEGACY:
            raise FaultError(f"unknown fault {name}")
        kind, side = LEGACY[name]
        return self.inject(FaultRequest(kind=kind, channel=channel, side=side, note=f"legacy {name}"))

    def clear(self, channel: str | None = None) -> list[Fault]:
        gone = [f for f in self.active.values() if channel is None or f.channel == channel]
        for f in gone:
            del self.active[f.id]
        return gone

    def remove(self, fault_id: str) -> Fault | None:
        return self.active.pop(fault_id, None)

    # ------------------------------------------------------------------ queries
    def on(self, component: str) -> list[Fault]:
        return [f for f in self.active.values() if f.component_id == component]

    def kinds_on(self, components: tuple[str, ...] | list[str]) -> dict[str, Fault]:
        """kind -> fault, over a set of components (a tile's chain)."""
        out: dict[str, Fault] = {}
        for f in self.active.values():
            if f.component_id in components:
                out.setdefault(f.kind, f)
        return out

    # ------------------------------------------------------------------ restart (the fix)
    def restart(self, channel: str, system: str, side: str | None = None) -> RestartResult:
        """Restart a system's components on a channel (both sides unless `side`): clears their faults."""
        est = self.estate
        if channel in est.contributions:
            own = "link" if est.contributions[channel] == "contribution" else "source"
            comps = est.components_of(channel, own if system in ("source", "link") else system)
        else:
            if channel not in est.channels:
                raise FaultError(f"unknown channel {channel}")
            if system == "link":
                link = est.inputs.get(channel)
                comps = est.components_of(link, "link") if link else []
            else:
                comps = est.components_of(channel, system, side)
        if not comps:
            raise FaultError(f"no {system} on {channel}")
        cleared: list[FaultKind] = []
        for c in comps:
            for f in self.on(c.id):
                del self.active[f.id]
                cleared.append(f.kind)
            self.restarts[c.id] = self.restarts.get(c.id, 0) + 1
        return RestartResult(
            channel=channel,
            system=comps[0].system,  # type: ignore[arg-type]
            side=side,  # type: ignore[arg-type]
            restarted=True,
            cleared_faults=sorted(set(cleared)),  # type: ignore[arg-type]
        )
