"""The running estate: one tick a second.

    tick ─▶ automatic changeover (channels that have one: the on-air side lost signal, the other is fine ─▶ switch)
         ─▶ for every multiviewer source: faults ─▶ impairments (model) ─▶ renderer (real picture + sound changes)
                                                   renderer measurements + probe faults ─▶ probe ─▶ alarms, meters
         ─▶ SourceState for every source ─▶ WS subscribers (multiviewer stream)
    every emit_s ─▶ component logs (LogEvent) + events (faults, restarts, alarms) ─▶ backend POST /ingest/batch

Faults, restarts and changeovers come in through the API (main.py) and the chaos CLI. The clock is injectable so
tests run a scenario without waiting.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from miva_contracts import HealthSample, LogEvent, Side
from miva_contracts.console import SourceMetrics, SourceState, WallCell, WallLayout
from miva_contracts.estate import (
    ChangeoverResult,
    ComponentStatus,
    EstateStatus,
    Fault,
    FaultRequest,
    MultiviewerSnapshot,
    RestartResult,
    Topology,
    TopologyEdge,
    TopologyNode,
)

from .estate import PATH_SYSTEMS, Estate, Tile, component_id
from .faults import FaultBook
from .model import DOWN_KINDS, Impairments, impairments
from .probes import Probe, ProbeReading
from .renderer import FfmpegRenderer, NullRenderer, Renderer

log = logging.getLogger("miva_simulator.engine")

PROBE_FAULTS = {"probe_false_freeze", "probe_false_black", "probe_offline"}
SIDES = ("A", "B")


def _tc(now: datetime) -> str:
    return now.strftime("%H:%M:%S:") + f"{int(now.microsecond / 40000):02d}"


class Simulator:
    def __init__(
        self,
        estate: Estate,
        *,
        media: bool,
        live_dir: Path,
        stream_base: str = "",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        mono: Callable[[], float] = time.monotonic,
    ) -> None:
        self.estate, self.clock, self.mono = estate, clock, mono
        self.media = media and estate.library_built
        self.live_dir, self.stream_base = live_dir, stream_base.rstrip("/")
        self.faults = FaultBook(estate, clock)
        self.on_air: dict[str, str] = {ch: "A" for ch in estate.channels}
        self.probes = {t: Probe(t) for t in estate.tiles}
        self.imps: dict[str, Impairments] = {}
        self.readings: dict[str, ProbeReading] = {}
        self.sources: dict[str, SourceState] = {}
        self.events: list[LogEvent] = []  # one-off log lines waiting for the next emit
        self.subscribers: set[asyncio.Queue] = set()
        self.started_at = clock()
        self._epoch = mono()
        self._raised: dict[tuple[str, str], bool] = {}
        self.renderers: dict[str, Renderer] = {}
        for tid, tile in estate.tiles.items():
            if self.media:
                self.renderers[tid] = FfmpegRenderer(
                    tid, self._playlist_file(tile.feed), live_dir / tid, lambda f=tile.feed: self.position(f)
                )
            else:
                self.renderers[tid] = NullRenderer(tid)

    # ------------------------------------------------------------------ lifecycle
    def _playlist_file(self, feed: str) -> Path:
        path = self.live_dir / "playlists" / f"{feed}.ffconcat"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = ["ffconcat version 1.0"] + [f"file '{a.file}'" for a in self.estate.playlists[feed] if a.file]
        path.write_text("\n".join(lines) + "\n")
        return path

    def position(self, feed: str) -> float:
        return (self.mono() - self._epoch) % self.estate.playlist_s(feed)

    async def start(self) -> None:
        for r in self.renderers.values():
            await r.start()
        log.info("estate started", extra={"sources": len(self.renderers), "media": "live" if self.media else "off"})

    async def stop(self) -> None:
        for r in self.renderers.values():
            await r.stop()

    async def run(
        self, tick_s: float = 1.0, emit: Callable[[list[LogEvent]], object] | None = None, emit_s: float = 2.0
    ):
        last_emit = 0.0
        while True:
            self.tick()
            self.publish()
            if emit and self.mono() - last_emit >= emit_s:
                last_emit = self.mono()
                batch = self.logs()
                res = emit(batch)
                if asyncio.iscoroutine(res):
                    await res
            await asyncio.sleep(tick_s)

    # ------------------------------------------------------------------ the tick
    def tick(self) -> None:
        now = self.clock()
        est = self.estate
        self._auto_changeover(now)
        for tid, tile in est.tiles.items():
            imp = impairments(tile, self.faults, now)
            self.imps[tid] = imp
            r = self.renderers[tid]
            r.apply(imp)
            pf = {f.kind for f in self.faults.on(tile.probe)} & PROBE_FAULTS
            reading = self.probes[tid].read(r.measurement(), imp, pf, now)
            self.readings[tid] = reading
            self.sources[tid] = self._source_state(tile, reading, now)
            self._alarm_events(tile, now)

    def _alarm_events(self, tile: Tile, now: datetime) -> None:
        state = self.sources[tile.id]
        current = {a.kind: a for a in state.alarms}
        for kind in ("no_signal", "black", "freeze", "silence", "loudness", "lipsync", "macroblocking"):
            key = (tile.id, kind)
            was, is_ = self._raised.get(key, False), kind in current
            if was == is_:
                continue
            self._raised[key] = is_
            a = current.get(kind)
            msg = f"{tile.id}: {kind} alarm {'raised' if is_ else 'cleared'}" + (
                f" ({a.value})" if a and a.value else ""
            )
            self.events.append(
                LogEvent(
                    ts=now,
                    system="multiviewer",
                    channel=tile.channel or tile.id,
                    side=Side(tile.side) if tile.side else None,
                    level="WARN" if is_ else "INFO",
                    message=msg,
                    attrs={"source_id": tile.id, "alarm": kind, "raised": is_, "on_air": state.on_air},
                )
            )

    # ------------------------------------------------------------------ redundancy (A/B) and the changeover unit
    def path_down(self, channel: str, side: str) -> bool:
        """Nothing comes out of the path: a component in its chain (or the link upstream) is gone."""
        return bool(self.faults.kinds_on(self.estate.tiles[f"{channel}-{side}"].chain).keys() & DOWN_KINDS)

    def protection(self, channel: str) -> tuple[str, str | None]:
        """(state, the lost side when one is): ok | lost (on air from the healthy side, unprotected) |
        on_air_down (the on-air side lost, the other fine: a changeover would fix it) | none (both lost: off air)."""
        down = [s for s in SIDES if self.path_down(channel, s)]
        if not down:
            return "ok", None
        if len(down) == 2:
            return "none", None
        return ("on_air_down" if self.on_air[channel] == down[0] else "lost"), down[0]

    def _auto_changeover(self, now: datetime) -> None:
        """The changeover unit on channels that have one: on loss of signal it puts the other side on air, if that
        side is fine (a real unit switches within a frame). It does not switch back on its own (non-revertive)."""
        for ch in self.estate.auto_changeover:
            on = self.on_air[ch]
            other = "B" if on == "A" else "A"
            if self.path_down(ch, on) and not self.path_down(ch, other):
                self.on_air[ch] = other
                log.info("automatic changeover", extra={"channel": ch, "on_air": other})
                self.events.append(
                    LogEvent(
                        ts=now,
                        system="router",
                        channel=ch,
                        side=Side(on),
                        level="WARN",
                        message=f"automatic changeover: side {on} lost signal; {ch} on air from side {other}",
                        attrs={"on_air_side": other, "automatic": True, "lost_side": on, "on_air": False},
                    )
                )

    def _router_log(self, ch: str, now: datetime) -> LogEvent:
        state, lost = self.protection(ch)
        on = self.on_air[ch]
        msg = {
            "ok": f"on air from side {on}; both paths healthy",
            "lost": f"side {lost} lost; on air from side {on}, unprotected (no backup)",
            "on_air_down": f"on-air side {lost} lost; side {'B' if lost == 'A' else 'A'} healthy, not switched",
            "none": f"both paths lost; {ch} off air",
        }[state]
        return LogEvent(
            ts=now, system="router", channel=ch, side=Side(lost) if lost else None,
            level="INFO" if state == "ok" else "WARN", message=msg,
            attrs={"on_air_side": on, "protection": state, "paths_down": {"ok": 0, "none": 2}.get(state, 1),
                   # is what this line is about on air: the lost side is not when the healthy one took over
                   "on_air": state != "lost",
                   "on_air_output": "down" if state in ("on_air_down", "none") else "ok",
                   "automatic_changeover": ch in self.estate.auto_changeover},
        )  # fmt: skip

    def _on_air(self, tile: Tile) -> bool:
        if tile.channel is None:
            return False
        return self.on_air[tile.channel] == tile.side

    def _source_state(self, tile: Tile, r: ProbeReading, now: datetime) -> SourceState:
        on_air = self._on_air(tile)
        alarms = self.probes[tile.id].alarms(on_air) if r.online else []
        status = (
            "idle"
            if not r.online
            else "critical"
            if any(a.severity == "critical" for a in alarms)
            else "warning"
            if alarms
            else "ok"
        )
        side = tile.side
        enc = f"ENC-{tile.channel[3:]}{side}" if tile.channel and side else None
        stream = f"{self.stream_base}/live/{tile.id}/index.m3u8" if self.media else None
        return SourceState(
            id=tile.id,
            channel=tile.channel,
            name=tile.name,
            side=side,  # type: ignore[arg-type]
            role=tile.role,  # type: ignore[arg-type]
            group=tile.group,
            on_air=on_air,
            status=status,  # type: ignore[arg-type]
            alarms=alarms,
            metrics=SourceMetrics(
                loudness_lufs=r.loudness_lufs if r.online else None,
                audio_dbfs=r.peaks if r.online else None,
                lipsync_ms=r.lipsync_ms if r.online and tile.channel else None,
                video_format="1080i25",
                encoder=enc,
                timecode=_tc(now) if r.online else None,
            ),
            thumbnail_url=None,
            stream_url=stream,
            updated_at=now,
        )

    # ------------------------------------------------------------------ multiviewer
    def publish(self) -> None:
        frame = {"type": "sources", "sources": [s.model_dump(mode="json") for s in self.sources.values()]}
        for q in list(self.subscribers):
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()  # a slow client gets the newest frame, not a backlog
            q.put_nowait(frame)

    def layouts(self) -> list[WallLayout]:
        return [
            WallLayout(
                id=lo.id,
                name=lo.name,
                multiviewer_id=self.estate.multiviewer_id,
                columns=lo.columns,
                rows=lo.rows,
                cells=[WallCell(source_id=s, x=x, y=y, w=w, h=h) for s, x, y, w, h in lo.cells],
            )
            for lo in self.estate.layouts
        ]

    def snapshot(self) -> MultiviewerSnapshot:
        if not self.sources:
            self.tick()
        return MultiviewerSnapshot(
            generated_at=self.clock(),
            multiviewer_id=self.estate.multiviewer_id,
            sources=list(self.sources.values()),
            layouts=self.layouts(),
        )

    # ------------------------------------------------------------------ control (faults, fixes)
    def inject(self, req: FaultRequest) -> list[Fault]:
        faults = self.faults.inject(req)
        for f in faults:
            log.info("fault injected", extra={"fault": f.kind, "component": f.component_id, "id": f.id})
            self._onset_event(f)
        self._auto_changeover(self.clock())  # at once, as the unit would: no log line shows a lost side on air
        return faults

    def _onset_event(self, f: Fault) -> None:
        """The log line the broken component itself writes when it breaks (once)."""
        lines = {
            "encoder_crash": ("ERROR", "encoder process exited unexpectedly (signal 11)"),
            "encoder_degraded": ("WARN", "output bitrate below target, continuity errors on output TS"),
            "playout_black": ("ERROR", "clip not found on media server; playing black"),
            "playout_crash": ("ERROR", "playout engine exited unexpectedly (exit code 139); pod not ready"),
            "lipsync_drift": ("WARN", "reference unstable; audio alignment drifting"),
            "audio_mute": ("WARN", "programme output 1-2: mute ON"),
            "link_loss": ("ERROR", "carrier lost; no lock"),
            "source_feed_loss": ("ERROR", "input signal lost"),
        }
        if f.kind not in lines:
            return
        level, msg = lines[f.kind]
        self.events.append(
            LogEvent(
                ts=f.started_at,
                system=f.system,
                channel=f.channel,
                side=Side(f.side) if f.side else None,
                level=level,
                message=msg,
                attrs={"component": f.component_id, "on_air": self.on_air.get(f.channel) == f.side},
            )
        )

    def clear(self, channel: str | None = None) -> list[Fault]:
        """Put the estate back for the next demo: no faults, and side A on air again (where it was cleared)."""
        gone = self.faults.clear(channel)
        for ch in [channel] if channel in self.on_air else ([] if channel else list(self.on_air)):
            self.changeover(ch, "A")
        log.info("faults cleared", extra={"channel": channel or "all", "count": len(gone)})
        return gone

    def restart(self, channel: str, system: str, side: str | None = None) -> RestartResult:
        res = self.faults.restart(channel, system, side)
        now = self.clock()
        for c in self.estate.components_of(channel, res.system, side) or []:
            self.events.append(
                LogEvent(
                    ts=now,
                    system=c.system,
                    channel=channel,
                    side=Side(c.side) if c.side else None,
                    level="INFO",
                    message="restarted; running",
                    attrs={"component": c.id, "restarts": self.faults.restarts.get(c.id, 0)},
                )
            )
        log.info("restart", extra={"channel": channel, "system": system, "cleared": res.cleared_faults})
        return res

    def changeover(self, channel: str, side: str) -> ChangeoverResult:
        if channel not in self.on_air:
            raise KeyError(channel)
        changed = self.on_air[channel] != side
        self.on_air[channel] = side
        if changed:
            self.events.append(
                LogEvent(
                    ts=self.clock(),
                    system="router",
                    channel=channel,
                    level="INFO",
                    message=f"changeover: {channel} on air from side {side}",
                    attrs={"on_air_side": side},
                )
            )
        return ChangeoverResult(channel=channel, on_air=side, changed=changed)  # type: ignore[arg-type]

    # ------------------------------------------------------------------ what systems report
    def logs(self) -> list[LogEvent]:
        """One round of component logs (periodic) plus the one-off events since the last round."""
        now = self.clock()
        out, self.events = self.events, []
        est = self.estate
        out += [self._router_log(ch, now) for ch in est.channels]
        for tid, tile in est.tiles.items():
            r = self.readings.get(tid)
            imp = self.imps.get(tid, Impairments())
            if tile.channel is None:
                out += self._contribution_logs(tile, r, now)
                continue
            ch, side = tile.channel, tile.side
            sd = Side(side)
            on_air = self._on_air(tile)
            mine = {f.kind for comp in tile.chain for f in self.faults.on(comp)}
            per = {s: {f.kind for f in self.faults.on(component_id(s, ch, side))} for s in PATH_SYSTEMS}
            lost = bool(per["source"] & {"source_feed_loss"}) or "link_loss" in mine
            src_silent = bool(per["source"] & {"source_silence"}) or lost
            out.append(
                LogEvent(
                    ts=now, system="source", channel=ch, side=sd,
                    level="ERROR" if lost else ("WARN" if src_silent else "INFO"),
                    message="input signal lost" if lost else ("input audio silent" if src_silent else "input ok"),
                    attrs={"on_air": on_air, "signal": "lost" if lost else "ok",
                           "audio_dbfs": -90 if src_silent else -18},
                )
            )  # fmt: skip
            truncated = bool(per["playout"] & {"asset_truncated", "asset_corrupt"})
            pl_black = "playout_black" in per["playout"] or lost
            feed = tile.feed
            asset, into = est.now_playing(feed, self.position(feed))
            if "playout_crash" in per["playout"]:  # the pod is up, its engine is not: the supervisor reports it
                out.append(
                    LogEvent(
                        ts=now, system="playout", channel=ch, side=sd, level="WARN",
                        message="playout engine not running (exit code 139); pod not ready, no output",
                        attrs={"on_air": on_air, "status": "down", "ready": False, "output": "none",
                               "restarts": self.faults.restarts.get(component_id("playout", ch, side), 0)},
                    )
                )  # fmt: skip
            else:
                out.append(
                    LogEvent(
                        ts=now, system="playout", channel=ch, side=sd,
                        level="ERROR" if "asset_corrupt" in per["playout"] else ("WARN" if pl_black else "INFO"),
                        message="next asset duration below slot" if truncated
                        else ("output black" if pl_black else f"playing {asset.id}"),
                        attrs={"on_air": on_air, "duration_delta_s": 1080 if truncated else 0, "next_in_min": 25,
                               "asset": asset.id, "position_s": round(into, 1),
                               "output": "black" if pl_black else "ok"},
                    )
                )  # fmt: skip
            drift = imp.audio_delay_ms if "lipsync_drift" in per["frame_sync"] else 0.0
            out.append(
                LogEvent(
                    ts=now, system="frame_sync", channel=ch, side=sd,
                    level="WARN" if drift else "INFO",
                    message="reference unstable" if drift else "locked to reference",
                    attrs={"on_air": on_air, "ref_locked": not drift, "audio_delay_ms": drift},
                )
            )  # fmt: skip
            muted = "audio_mute" in per["audio"]
            out.append(
                LogEvent(
                    ts=now, system="audio", channel=ch, side=sd,
                    level="WARN" if muted else "INFO",
                    message="programme output 1-2 muted" if muted else "programme output ok",
                    attrs={"on_air": on_air, "muted": muted},
                )
            )  # fmt: skip
            if "encoder_crash" not in per["encoder"]:
                bad = "encoder_degraded" in per["encoder"]
                out.append(
                    LogEvent(
                        ts=now, system="encoder", channel=ch, side=sd,
                        level="WARN" if bad else "INFO",
                        message="continuity errors on output TS" if bad else "encoding",
                        attrs={"on_air": on_air, "bitrate_mbps": imp.bitrate_mbps, "cc_errors": imp.cc_errors},
                    )
                )  # fmt: skip
            if r is not None and r.online:
                out.append(self._probe_log(ch, sd, on_air, r, now))
        return out

    def _probe_log(self, ch: str, side: Side | None, on_air: bool, r: ProbeReading, now: datetime) -> LogEvent:
        bad = r.no_signal or r.black or r.frozen or r.silent
        msg = (
            "no signal" if r.no_signal else "black detected" if r.black else "frozen picture" if r.frozen
            else "audio silent" if r.silent else "picture ok"
        )  # fmt: skip
        return LogEvent(
            ts=now,
            system="probe",
            channel=ch,
            side=side,
            level="WARN" if bad else "INFO",
            message=msg,
            attrs={
                "on_air": on_air,
                "black": r.black,
                "frozen": r.frozen,
                "silence": r.silent,
                "audio_dbfs": max(r.peaks) if r.peaks else None,
                "loudness_lufs": r.loudness_lufs,
                "lipsync_ms": r.lipsync_ms,
                "cc_errors": r.cc_errors,
            },
        )

    def _contribution_logs(self, tile: Tile, r: ProbeReading | None, now: datetime) -> list[LogEvent]:
        lost = any(f.kind == "link_loss" for f in self.faults.on(tile.chain[0]))
        sys_ = self.estate.components[tile.chain[0]].system
        out = [
            LogEvent(
                ts=now, system=sys_, channel=tile.id, level="ERROR" if lost else "INFO",
                message="carrier lost; no lock" if lost else "locked",
                attrs={"signal": "lost" if lost else "ok", "cn_margin_db": 0.0 if lost else 6.5},
            )
        ]  # fmt: skip
        if r is not None and r.online:
            out.append(self._probe_log(tile.id, None, False, r, now))
        return out

    def health(self) -> list[HealthSample]:
        now = self.clock()
        out = []
        for c in self.estate.components.values():
            kinds = {f.kind for f in self.faults.on(c.id)}
            status = "down" if kinds & DOWN_KINDS else ("degraded" if kinds else "ok")
            metrics: dict[str, float | int | str | bool] = {"on_air": self.on_air.get(c.channel) == c.side}
            if c.system == "encoder":
                tile = self.estate.tiles.get(f"{c.channel}-{c.side}")
                imp = self.imps.get(tile.id) if tile else None
                metrics["bitrate_mbps"] = imp.bitrate_mbps if imp else 12.0
            out.append(
                HealthSample(
                    ts=now,
                    system=c.system,
                    channel=c.channel,
                    side=Side(c.side) if c.side else None,
                    status=status,
                    metrics=metrics,
                )
            )
        return out

    def components(self, channel: str | None = None, system: str | None = None) -> list[ComponentStatus]:
        out = []
        for c in self.estate.components.values():
            if (channel and c.channel != channel) or (system and c.system != system):
                continue
            kinds = sorted({f.kind for f in self.faults.on(c.id)})
            status = "down" if set(kinds) & DOWN_KINDS else ("degraded" if kinds else "running")
            out.append(
                ComponentStatus(
                    pod=c.id,
                    channel=c.channel,
                    system=c.system,  # type: ignore[arg-type]
                    side=c.side,  # type: ignore[arg-type]
                    on_air=self.on_air.get(c.channel) == c.side,
                    status=status,  # type: ignore[arg-type]
                    restarts=self.faults.restarts.get(c.id, 0),
                    faults=kinds,  # type: ignore[arg-type]
                )
            )
        return out

    def status(self) -> EstateStatus:
        return EstateStatus(
            started_at=self.started_at,
            media="live" if self.media else "off",
            renderers_running=sum(1 for r in self.renderers.values() if r.running),
            sources=len(self.estate.tiles),
            faults=list(self.faults.active.values()),
            on_air=dict(self.on_air),  # type: ignore[arg-type]
        )

    def topology(self) -> Topology:
        est = self.estate
        nodes: list[TopologyNode] = []
        edges: list[TopologyEdge] = []
        for cid, name in est.channels.items():
            nodes.append(TopologyNode(id=cid, label="Channel", type="channel", name=name, channel=cid))
        for sid, role in est.contributions.items():
            nodes.append(TopologyNode(id=sid, label="Source", type=role, name=est.tiles[sid].name))
        for c in est.components.values():
            label = "Probe" if c.system == "probe" else "Component"
            nodes.append(
                TopologyNode(id=c.id, label=label, type=c.system, name=c.name, channel=c.channel, side=c.side)  # type: ignore[arg-type]
            )
        for tile in est.tiles.values():
            if tile.channel:
                pid = f"path-{tile.id.lower()}"
                nodes.append(
                    TopologyNode(id=pid, label="Path", type="path", name=tile.id, channel=tile.channel, side=tile.side)  # type: ignore[arg-type]
                )
                edges.append(TopologyEdge(src=tile.channel, dst=pid, rel="HAS_PATH"))
                own = [c for c in tile.chain if est.components[c].channel == tile.channel]
                edges += [TopologyEdge(src=pid, dst=c, rel="INCLUDES", order=i) for i, c in enumerate(own)]
            else:
                edges.append(TopologyEdge(src=tile.id, dst=tile.chain[0], rel="INCLUDES", order=0))
            edges += [TopologyEdge(src=a, dst=b, rel="FEEDS") for a, b in zip(tile.chain, tile.chain[1:], strict=False)]
            edges.append(TopologyEdge(src=tile.probe, dst=tile.chain[-1], rel="MONITORS"))
        uniq = {(e.src, e.dst, e.rel): e for e in edges}
        return Topology(version=est.version, generated_at=self.clock(), nodes=nodes, edges=list(uniq.values()))
