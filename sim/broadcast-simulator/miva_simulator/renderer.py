"""Renders each multiviewer source as real picture + sound, and measures it (the probe's eyes and ears).

`FfmpegRenderer`: one long-running ffmpeg per source.

    playlist (concat, looped, real time) ─▶ lutyuv@black ─▶ scale@pix ─▶ split ─┬─▶ x264 ─▶ HLS  media/.live/<id>/
                                                                               └─▶ signalstats · freezedetect
                                       ─▶ volume@gain ─▶ adelay@sync ─▶ split ─┬─▶ AAC ──┘
                                                                               └─▶ ebur128 · astats (peak L/R)
Faults change the picture / sound WITHOUT restarting: filter commands go to ffmpeg's stdin ("c<filter> -1 <cmd>
<arg>"). The measurements come back as frame metadata on stderr and are parsed here, so a black alarm means the
picture really is black. If ffmpeg exits it is restarted at the feed's current position.

`NullRenderer`: no processes; measurements derived from the impairments (tests, `SIM_MEDIA=0`, cloud).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from .model import CLEAN, Impairments

log = logging.getLogger("miva_simulator.renderer")

WIDTH, HEIGHT, FPS = 426, 240, 25
STALE_S = 4.0
_META = re.compile(r"(lavfi\.[\w.]+)=(\S+)")


@dataclass(frozen=True)
class Measurement:
    yavg: float  # mean luma (16 = black)
    frozen: bool
    loudness_s: float  # short-term loudness, LUFS
    peak_l: float  # dBFS over the last 0.5 s
    peak_r: float
    at: float  # time.monotonic() of the newest reading


class Renderer(Protocol):
    source_id: str

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def apply(self, imp: Impairments) -> None: ...
    def measurement(self) -> Measurement | None: ...
    @property
    def running(self) -> bool: ...


def _db(v: str) -> float:
    try:
        x = float(v)
    except ValueError:
        return -120.0
    return -120.0 if math.isinf(x) or math.isnan(x) else max(x, -120.0)


class NullRenderer:
    """Measurements from the impairments alone. No picture."""

    def __init__(self, source_id: str, clock: Callable[[], float] = time.monotonic) -> None:
        self.source_id, self.clock = source_id, clock
        self.imp = CLEAN

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    @property
    def running(self) -> bool:
        return True

    def apply(self, imp: Impairments) -> None:
        self.imp = imp

    def measurement(self) -> Measurement:
        i = self.imp
        silent = i.silent
        peak = -120.0 if silent else -12.0 + i.gain_db
        return Measurement(
            yavg=16.0 if i.black else 80.0,
            frozen=False,
            loudness_s=-120.0 if silent else -23.0 + i.gain_db,
            peak_l=peak,
            peak_r=peak,
            at=self.clock(),
        )


class FfmpegRenderer:
    def __init__(
        self,
        source_id: str,
        playlist: Path,
        out_dir: Path,
        position_s: Callable[[], float],
        *,
        video_kbps: int = 400,
        restart_backoff_s: float = 2.0,
    ) -> None:
        self.source_id, self.playlist, self.out_dir, self.position_s = source_id, playlist, out_dir, position_s
        self.video_kbps, self.restart_backoff_s = video_kbps, restart_backoff_s
        self.want: Impairments = CLEAN
        self.sent: Impairments = CLEAN
        self.proc: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._m: dict[str, float] = {}
        self._frozen = False
        self._at = 0.0
        self.starts = 0

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._task is None:
            self._stopping = False
            self._task = asyncio.create_task(self._run(), name=f"render-{self.source_id}")

    async def stop(self) -> None:
        self._stopping = True
        if self.proc and self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.proc.kill()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def command(self, offset_s: float) -> list[str]:
        k = self.video_kbps
        graph = (
            f"[0:v]lutyuv@black=y=val:u=val:v=val,scale@pix=w={WIDTH}:h={HEIGHT},"
            f"scale={WIDTH}:{HEIGHT}:flags=neighbor,setsar=1,fps={FPS},split=2[vo][vp];"
            "[vp]fps=2,signalstats,freezedetect=n=-60dB:d=2,"
            "metadata=mode=print:key=lavfi.signalstats.YAVG,"
            "metadata=mode=print:key=lavfi.freezedetect.freeze_start,"
            "metadata=mode=print:key=lavfi.freezedetect.freeze_end,nullsink;"
            "[0:a]aresample=48000,volume@gain=volume=1,adelay@sync=delays=0:all=1,asplit=2[ao][ap];"
            "[ap]asetnsamples=n=24000,ebur128=metadata=1,"
            "astats=metadata=1:reset=1:measure_overall=none:measure_perchannel=Peak_level,"
            "ametadata=mode=print:key=lavfi.r128.S,ametadata=mode=print:key=lavfi.astats.1.Peak_level,"
            "ametadata=mode=print:key=lavfi.astats.2.Peak_level,anullsink"
        )
        return [
            "ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info",
            "-re", "-stream_loop", "-1", "-f", "concat", "-safe", "0",
            "-ss", f"{offset_s:.2f}", "-i", str(self.playlist),
            "-filter_complex", graph, "-map", "[vo]", "-map", "[ao]",
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-profile:v", "main",
            "-b:v", f"{k}k", "-maxrate", f"{int(k * 1.2)}k", "-bufsize", f"{k}k",
            "-g", str(FPS), "-keyint_min", str(FPS), "-sc_threshold", "0",
            "-c:a", "aac", "-b:a", "64k", "-ac", "2",
            "-f", "hls", "-hls_time", "1", "-hls_list_size", "6",
            "-hls_flags", "delete_segments+omit_endlist+append_list+discont_start+independent_segments",
            str(self.out_dir / "index.m3u8"),
        ]  # fmt: skip

    async def _run(self) -> None:
        while not self._stopping:
            if self.out_dir.exists() and self.starts == 0:
                shutil.rmtree(self.out_dir, ignore_errors=True)
            self.out_dir.mkdir(parents=True, exist_ok=True)
            self.proc = await asyncio.create_subprocess_exec(
                *self.command(self.position_s()),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            self.starts += 1
            self.sent = CLEAN
            self._frozen = False
            self._push()
            log.info("renderer started", extra={"source": self.source_id, "starts": self.starts})
            assert self.proc.stderr is not None
            tail: list[str] = []
            async for raw in self.proc.stderr:
                line = raw.decode(errors="replace")
                m = _META.search(line)
                if m:
                    self._read(m.group(1), m.group(2))
                elif "rror" in line:
                    tail = (tail + [line.strip()])[-5:]
            code = await self.proc.wait()
            if self._stopping:
                return
            log.warning(
                "renderer exited; restarting", extra={"source": self.source_id, "code": code, "stderr": tail[-3:]}
            )
            await asyncio.sleep(self.restart_backoff_s)

    # ------------------------------------------------------------------ measurements
    def _read(self, key: str, value: str) -> None:
        if key == "lavfi.freezedetect.freeze_start":
            self._frozen = True
        elif key == "lavfi.freezedetect.freeze_end":
            self._frozen = False
        elif key in ("lavfi.astats.1.Peak_level", "lavfi.astats.2.Peak_level", "lavfi.r128.S"):
            self._m[key] = _db(value)
        else:
            try:
                self._m[key] = float(value)
            except ValueError:
                return
        self._at = time.monotonic()

    def measurement(self) -> Measurement | None:
        if not self._m or time.monotonic() - self._at > STALE_S:
            return None
        m = self._m
        return Measurement(
            yavg=m.get("lavfi.signalstats.YAVG", 80.0),
            frozen=self._frozen,
            loudness_s=m.get("lavfi.r128.S", -120.0),
            peak_l=m.get("lavfi.astats.1.Peak_level", -120.0),
            peak_r=m.get("lavfi.astats.2.Peak_level", -120.0),
            at=self._at,
        )

    # ------------------------------------------------------------------ faults -> filter commands
    def apply(self, imp: Impairments) -> None:
        self.want = imp
        if self.running:
            self._push()

    def _push(self) -> None:
        want, sent = self.want, self.sent
        cmds: list[str] = []
        if want.black != sent.black:
            cmds += [
                f"lutyuv@black {c} {'16' if c == 'y' and want.black else '128' if want.black else 'val'}" for c in "yuv"
            ]
        if want.pixelate != sent.pixelate:
            p = max(want.pixelate, 1)
            cmds += [f"scale@pix w {WIDTH // p}", f"scale@pix h {HEIGHT // p}"]
        gain = 0.0 if want.silent else 10 ** (want.gain_db / 20)
        if want.silent != sent.silent or want.gain_db != sent.gain_db:
            cmds.append(f"volume@gain volume {gain:.3f}")
        if abs(want.audio_delay_ms - sent.audio_delay_ms) >= 5 or (want.audio_delay_ms == 0) != (
            sent.audio_delay_ms == 0
        ):
            cmds.append(f"adelay@sync delays {int(round(want.audio_delay_ms))}")
        if not cmds or not self.proc or not self.proc.stdin:
            return
        try:
            self.proc.stdin.write("".join(f"c{c.split(' ', 1)[0]} -1 {c.split(' ', 1)[1]}\n" for c in cmds).encode())
        except (BrokenPipeError, ConnectionResetError):
            return
        self.sent = replace(
            want, audio_delay_ms=want.audio_delay_ms if "adelay" in " ".join(cmds) else sent.audio_delay_ms
        )
