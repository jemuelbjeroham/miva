"""Call agents: what MIVA does with a phone call's audio (miva-wss, one agent run per call).

- `SampleCallAgent` (phone_audio.agent = "sample", the default): plays a fixed recording into the call
  (phone_audio.sample_file) and measures the caller's audio level per second. No model, nothing stored: for checking
  the virtual speaker / mic path end to end.
- `LiveCallAgent` (phone_audio.agent = "live"): Gemini Live (the voice agent's responder, prompt phone_call). The
  caller's audio goes in; MIVA's voice comes out; when the caller talks over MIVA, its queued voice is flushed.
  Paid: switched on explicitly. The caller's speech is UNTRUSTED: it never chooses a tool (this agent has none).

Audio is mono s16le: in at `in_rate` (16 kHz), out at `out_rate` (24 kHz), in `frame_ms` frames.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import wave
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Protocol

import numpy as np
from miva_config import Settings
from miva_contracts.call_audio import CallAudioHello, frame_bytes

from ..conversation.responder import Responder

log = logging.getLogger(__name__)


class CallOutput(Protocol):
    async def send_pcm(self, pcm: bytes) -> None: ...
    async def flush(self) -> None: ...


class CallAgent(Protocol):
    name: str

    async def run(self, call: CallAudioHello, inbound: AsyncIterator[bytes], out: CallOutput) -> None: ...


def dbfs(pcm: bytes) -> float:
    a = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    if a.size == 0:
        return -math.inf
    rms = math.sqrt(float(np.mean(a * a)))
    return 20 * math.log10(rms / 32768) if rms >= 1 else -math.inf


def load_wav(path: Path, rate: int) -> bytes:
    """A mono (or first-channel) s16 WAV, resampled linearly to `rate`, as raw s16le."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{path.name}: 16-bit PCM WAV needed")
        src_rate, ch = w.getframerate(), w.getnchannels()
        a = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")[::ch].astype(np.float64)
    if src_rate != rate and a.size:
        n = int(round(a.size * rate / src_rate))
        a = np.interp(np.linspace(0, a.size - 1, n), np.arange(a.size), a)
    return np.clip(a, -32768, 32767).astype("<i2").tobytes()


class LevelMeter:
    """The caller's audio level per second (dBFS), for the logs: is the call's audio reaching MIVA?"""

    def __init__(self, rate: int) -> None:
        self.second = rate * 2
        self._buf = bytearray()
        self.levels: list[float] = []
        self.total = 0

    def add(self, pcm: bytes) -> None:
        self.total += len(pcm)
        self._buf += pcm
        while len(self._buf) >= self.second:
            self.levels.append(round(dbfs(bytes(self._buf[: self.second])), 1))
            del self._buf[: self.second]

    def summary(self) -> dict:
        heard = [x for x in self.levels if x > -50]
        return {"seconds": len(self.levels), "seconds_with_sound": len(heard),
                "loudest_dbfs": max(heard, default=None), "levels": self.levels[-30:]}  # fmt: skip


class SampleCallAgent:
    name = "sample"

    def __init__(self, cfg: Settings, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self.cfg, self.sleep = cfg.phone_audio, sleep
        self.meter: LevelMeter | None = None
        self.played = 0

    async def run(self, call: CallAudioHello, inbound: AsyncIterator[bytes], out: CallOutput) -> None:
        self.meter = meter = LevelMeter(call.in_rate)

        async def listen() -> None:
            async for pcm in inbound:
                meter.add(pcm)

        listener = asyncio.create_task(listen())
        try:
            pcm = await asyncio.to_thread(self._load, call.out_rate)  # file work off the event loop
            if pcm is None:
                log.warning("sample agent: no sample_file; only listening", extra={"subject": call.subject})
            else:
                await self.sleep(self.cfg.sample_delay_s)
                for i in range(self.cfg.sample_repeat):
                    if i:
                        await self.sleep(self.cfg.sample_gap_s)
                    await self._play(pcm, call, out)
                log.info("sample played", extra={"subject": call.subject, "times": self.played,
                                                  "seconds": round(len(pcm) / 2 / call.out_rate, 1)})  # fmt: skip
            await listener  # keep measuring until the call's audio ends
        finally:
            listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await listener
            log.info("call audio heard", extra={"subject": call.subject, **meter.summary()})

    def _load(self, rate: int) -> bytes | None:
        f = self.cfg.sample_file
        return load_wav(Path(f), rate) if f is not None and Path(f).exists() else None

    async def _play(self, pcm: bytes, call: CallAudioHello, out: CallOutput) -> None:
        """In real time, frame by frame, so a flush or hang-up never leaves seconds of voice queued at the edge."""
        step = frame_bytes(call.out_rate, call.frame_ms)
        for i in range(0, len(pcm), step):
            await out.send_pcm(pcm[i : i + step])
            await self.sleep(call.frame_ms / 1000)
        self.played += 1


class LiveCallAgent:
    name = "live"
    OPENING = "The phone call is connected. Introduce yourself now, as your instructions say."

    def __init__(self, cfg: Settings, responder: Responder) -> None:
        self.cfg, self.responder = cfg.phone_audio, responder

    async def run(self, call: CallAudioHello, inbound: AsyncIterator[bytes], out: CallOutput) -> None:
        session = await self.responder.connect((), prompt=self.cfg.prompt)
        meter = LevelMeter(call.in_rate)

        async def caller() -> None:
            async for pcm in inbound:
                meter.add(pcm)
                await session.send_audio(pcm)

        async def miva() -> None:
            async for ev in session.events():
                if ev.kind == "audio":
                    await out.send_pcm(ev.pcm)
                elif ev.kind == "interrupted":
                    await out.flush()
                elif ev.kind in ("transcript", "input_transcript"):
                    log.debug("call transcript", extra={"subject": call.subject, "who": ev.kind,
                                                        "chars": len(ev.text)})  # fmt: skip

        tasks = [asyncio.create_task(caller()), asyncio.create_task(miva())]
        try:
            await session.send_text(self.OPENING, respond=True)
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            # the Gemini session is closed first and shielded: the server cancels this run when the call ends
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.shield(session.close())
            await asyncio.gather(*tasks, return_exceptions=True)
            log.info("live call agent done", extra={"subject": call.subject, **meter.summary()})
