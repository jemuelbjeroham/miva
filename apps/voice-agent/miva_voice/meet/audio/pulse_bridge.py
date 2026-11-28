"""PulseAudio bridge (Linux VM / Docker). Chrome plays the meeting into the `miva_speaker` null sink and uses
`miva_mic` (a virtual source fed by the `miva_voice` sink) as its microphone. See docker/meet-bot/pulse.sh.

IN : parec  <- miva_speaker.monitor   (mixed meeting audio, 16 kHz mono s16le)
OUT: pacat  -> miva_voice             (MIVA's voice; restarted on flush to drop queued audio)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from playwright.async_api import BrowserContext, Page

from ...core.bus import EventBus
from ...core.clock import Clock
from ...core.events import MIX, AudioChunk
from ...core.topics import AUDIO_MIX

log = logging.getLogger(__name__)


def parec_cmd(binary: str, device: str, rate: int) -> list[str]:
    return [
        binary,
        f"--device={device}",
        "--format=s16le",
        f"--rate={rate}",
        "--channels=1",
        "--raw",
        "--latency-msec=20",
    ]


def pacat_cmd(binary: str, device: str, rate: int) -> list[str]:
    return [
        binary,
        "--playback",
        f"--device={device}",
        "--format=s16le",
        f"--rate={rate}",
        "--channels=1",
        "--raw",
        "--latency-msec=40",
    ]


class PulseAudioBridge:
    def __init__(
        self,
        bus: EventBus,
        clock: Clock,
        *,
        sample_rate: int = 16_000,
        chunk_ms: int = 100,
        source: str = "miva_speaker.monitor",
        sink: str = "miva_voice",
        parec: str = "parec",
        pacat: str = "pacat",
    ) -> None:
        self.bus, self.clock, self.rate = bus, clock, sample_rate
        self.chunk_bytes = 2 * sample_rate * chunk_ms // 1000
        self.source, self.sink, self.parec, self.pacat = source, sink, parec, pacat
        self._rec: asyncio.subprocess.Process | None = None
        self._play: asyncio.subprocess.Process | None = None
        self._play_rate: int | None = None
        self._reader: asyncio.Task | None = None

    async def install(self, context: BrowserContext) -> None:
        self._rec = await asyncio.create_subprocess_exec(
            *parec_cmd(self.parec, self.source, self.rate), stdout=asyncio.subprocess.PIPE
        )
        self._reader = asyncio.create_task(self._read(), name="pulse-reader")

    async def attach(self, page: Page) -> None:
        return None

    async def _read(self) -> None:
        assert self._rec and self._rec.stdout
        try:
            while True:
                data = await self._rec.stdout.readexactly(self.chunk_bytes)
                self.bus.publish(AUDIO_MIX, AudioChunk(MIX, data, self.rate, self.clock.now()))
        except asyncio.IncompleteReadError:
            log.warning("parec ended")

    async def play(self, pcm: bytes, sample_rate: int) -> None:
        if self._play is None or self._play_rate != sample_rate:
            await self._stop_player()
            self._play = await asyncio.create_subprocess_exec(
                *pacat_cmd(self.pacat, self.sink, sample_rate), stdin=asyncio.subprocess.PIPE
            )
            self._play_rate = sample_rate
        assert self._play.stdin
        self._play.stdin.write(pcm)
        await self._play.stdin.drain()

    async def flush(self) -> None:
        await self._stop_player()

    async def _stop_player(self) -> None:
        p, self._play = self._play, None
        if p:
            with contextlib.suppress(ProcessLookupError):
                p.kill()
            await p.wait()

    async def close(self) -> None:
        await self._stop_player()
        if self._reader:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, asyncio.IncompleteReadError):
                await self._reader
        if self._rec:
            with contextlib.suppress(ProcessLookupError):
                self._rec.kill()
            await self._rec.wait()
