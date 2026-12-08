"""The call's audio in and out of PipeWire as raw PCM: pw-record from the virtual speaker, pw-play into the virtual mic.

WirePlumber (deploy/wireplumber/60-miva-call-routing.conf) wires every call: the phone's bluez_input (the caller)
plays into `miva_in`, and the phone's bluez_output (what the caller hears) records `miva_out`'s monitor.

IN : pw-record <- miva_in (its monitor)  16 kHz mono s16le, raw on stdout  (PipeWire converts from 8 kHz CVSD)
OUT: pw-play   -> miva_out               24 kHz mono s16le, raw on stdin   (PipeWire converts to 8 kHz CVSD)

Both streams refuse to fall back to another device (node.dont-fallback): if a virtual device is missing, the call's
audio goes nowhere rather than to the VM's sound card. `flush()` restarts pw-play, dropping MIVA's queued voice.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Protocol

log = logging.getLogger(__name__)


def record_cmd(binary: str, node: str, rate: int) -> list[str]:
    props = "{ stream.capture.sink = true node.dont-fallback = true node.name = miva_call_capture }"
    return [binary, "--target", node, "-P", props, "--rate", str(rate), "--channels", "1", "--format", "s16",
            "--raw", "-"]  # fmt: skip


def play_cmd(binary: str, node: str, rate: int) -> list[str]:
    props = "{ node.dont-fallback = true node.name = miva_call_voice }"
    return [binary, "--target", node, "-P", props, "--rate", str(rate), "--channels", "1", "--format", "s16",
            "--raw", "-"]  # fmt: skip


class AudioPipes(Protocol):
    async def start(self) -> None: ...
    async def read(self, n: int) -> bytes: ...  # b"": the capture stopped
    async def write(self, pcm: bytes) -> None: ...
    async def flush(self) -> None: ...
    async def close(self) -> None: ...


class PipeWirePipes:
    def __init__(self, in_node: str, out_node: str, in_rate: int, out_rate: int, *, record: str = "pw-record",
                 play: str = "pw-play") -> None:  # fmt: skip
        self.rec_cmd = record_cmd(record, in_node, in_rate)
        self.play_cmd = play_cmd(play, out_node, out_rate)
        self._rec: asyncio.subprocess.Process | None = None
        self._play: asyncio.subprocess.Process | None = None

    async def start(self) -> None:
        self._rec = await asyncio.create_subprocess_exec(
            *self.rec_cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        await self._start_play()

    async def _start_play(self) -> None:
        self._play = await asyncio.create_subprocess_exec(
            *self.play_cmd, stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )

    async def read(self, n: int) -> bytes:
        assert self._rec and self._rec.stdout
        try:
            return await self._rec.stdout.readexactly(n)
        except asyncio.IncompleteReadError:
            return b""

    async def write(self, pcm: bytes) -> None:
        if self._play is None or self._play.stdin is None or self._play.returncode is not None:
            await self._start_play()
        assert self._play and self._play.stdin
        try:
            self._play.stdin.write(pcm)
            await self._play.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            log.warning("pw-play stopped: restarting it")
            await self._stop(self._play)
            self._play = None

    async def flush(self) -> None:
        await self._stop(self._play)
        await self._start_play()

    async def close(self) -> None:
        await self._stop(self._play)
        await self._stop(self._rec)
        self._play = self._rec = None

    @staticmethod
    async def _stop(p: asyncio.subprocess.Process | None) -> None:
        if p is None or p.returncode is not None:
            return
        if p.stdin:
            with contextlib.suppress(Exception):
                p.stdin.close()
        with contextlib.suppress(ProcessLookupError):
            p.terminate()
        try:
            await asyncio.wait_for(p.wait(), 2)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                p.kill()
            await p.wait()
