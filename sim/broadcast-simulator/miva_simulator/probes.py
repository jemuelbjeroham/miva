"""Probes: from what the renderer measured (real picture + sound) to alarms and meters, with hold times.

A condition must hold for `raise_s` before its alarm raises, and be gone for `clear_s` before it clears, so a dark
scene or a quiet line of dialogue does not flap the wall. Lip-sync cannot be measured from the content, so it is
reported from the path's frame sync (as real probes do with a watermark); macroblocking from the transport stream's
continuity errors (TR 101 290 priority 1), as real probes flag a starved encoder. A broken probe lies (false freeze,
false black) or goes silent (offline); the picture itself is untouched.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from miva_contracts.console import SourceAlarm

from .model import Impairments
from .renderer import Measurement

BLACK_YAVG = 17.5  # mean luma at or below this is black (16 = legal black)
SILENCE_DBFS = -60.0  # both channels' peaks below this is silence
LOUD_LUFS = -15.0  # short-term loudness 8 LU over the house level (-23) is out of spec
LIPSYNC_WARN_MS, LIPSYNC_CRIT_MS = 45.0, 100.0  # audio late (EBU R37 says viewers notice from about +40 ms)

# kind -> (raise after s, clear after s). Calibrated on the library: natural fades to black last up to 6 s and static
# shots up to 10 s, so black waits 10 s and freeze about 15 s (freezedetect adds 2 s), as control-room probes do.
HOLD: dict[str, tuple[float, float]] = {
    "no_signal": (1.0, 2.0),
    "black": (10.0, 2.0),
    "freeze": (13.0, 2.0),
    "silence": (4.0, 2.0),
    "loudness": (10.0, 4.0),
    "lipsync": (3.0, 3.0),
    "macroblocking": (3.0, 3.0),
}
ALWAYS_CRITICAL = {"no_signal"}
CRITICAL_ON_AIR = {"black", "freeze", "silence"}


@dataclass
class _Cond:
    since: datetime | None = None  # condition seen continuously since
    gone_since: datetime | None = None
    raised_at: datetime | None = None


@dataclass
class ProbeReading:
    online: bool
    black: bool = False
    frozen: bool = False
    silent: bool = False
    loudness_lufs: float | None = None
    peaks: tuple[float, float] | None = None
    lipsync_ms: float | None = None
    cc_errors: int = 0
    no_signal: bool = False


@dataclass
class Probe:
    source_id: str
    conds: dict[str, _Cond] = field(default_factory=dict)
    last: ProbeReading = field(default_factory=lambda: ProbeReading(online=True))

    def read(self, m: Measurement | None, imp: Impairments, probe_faults: set[str], now: datetime) -> ProbeReading:
        if "probe_offline" in probe_faults:
            self.conds.clear()
            self.last = ProbeReading(online=False)
            return self.last
        if m is None:  # renderer not up yet / restarting: no data is not "black"
            r = ProbeReading(
                online=True, no_signal=imp.no_signal, lipsync_ms=imp.audio_delay_ms, cc_errors=imp.cc_errors
            )
        else:
            r = ProbeReading(
                online=True,
                black=m.yavg <= BLACK_YAVG,
                frozen=m.frozen,
                silent=max(m.peak_l, m.peak_r) < SILENCE_DBFS,
                loudness_lufs=None if m.loudness_s <= -70 else round(m.loudness_s, 1),
                peaks=(round(max(m.peak_l, -90.0), 1), round(max(m.peak_r, -90.0), 1)),
                lipsync_ms=round(imp.audio_delay_ms, 1),
                cc_errors=imp.cc_errors,
                no_signal=imp.no_signal,
            )
        if "probe_false_black" in probe_faults:
            r.black = True
        if "probe_false_freeze" in probe_faults:
            r.frozen = True
        self.last = r
        self._track(r, now)
        return r

    def _track(self, r: ProbeReading, now: datetime) -> None:
        active = {
            "no_signal": r.no_signal,
            "black": r.black and not r.no_signal,
            "freeze": r.frozen and not r.black and not r.no_signal,
            "silence": r.silent and not r.no_signal,
            "loudness": r.loudness_lufs is not None and r.loudness_lufs > LOUD_LUFS,
            "lipsync": r.lipsync_ms is not None and abs(r.lipsync_ms) > LIPSYNC_WARN_MS,
            "macroblocking": r.cc_errors > 0 and not r.black and not r.no_signal,
        }
        for kind, on in active.items():
            c = self.conds.setdefault(kind, _Cond())
            up, down = HOLD[kind]
            if on:
                c.gone_since = None
                c.since = c.since or now
                if c.raised_at is None and (now - c.since).total_seconds() >= up:
                    c.raised_at = now
            else:
                c.since = None
                if c.raised_at is not None:
                    c.gone_since = c.gone_since or now
                    if (now - c.gone_since).total_seconds() >= down:
                        c.raised_at = c.gone_since = None

    def alarms(self, on_air: bool) -> list[SourceAlarm]:
        r = self.last
        out = []
        for kind, c in self.conds.items():
            if c.raised_at is None:
                continue
            if kind == "lipsync":
                sev = "critical" if abs(r.lipsync_ms or 0) > LIPSYNC_CRIT_MS else "warning"
                value = f"{(r.lipsync_ms or 0):+.0f} ms"
            elif kind == "loudness":
                sev, value = "warning", (f"{r.loudness_lufs:.0f} LUFS" if r.loudness_lufs is not None else None)
            elif kind == "macroblocking":
                sev, value = "warning", f"{r.cc_errors} CC errors/s"
            else:
                sev = "critical" if kind in ALWAYS_CRITICAL or (kind in CRITICAL_ON_AIR and on_air) else "warning"
                value = None
            out.append(SourceAlarm(kind=kind, severity=sev, since=c.raised_at, value=value))  # type: ignore[arg-type]
        return sorted(out, key=lambda a: (a.severity != "critical", a.since))
