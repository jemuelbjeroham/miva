"""Test-call recording (phone_audio.record_calls; off unless switched on): each call's audio as two WAVs in
phone_audio.record_dir: `<time>-<session>-caller.wav` (16 kHz, what MIVA heard) and `-miva.wav` (24 kHz, what MIVA
said, placed at the moment it was sent, so the two line up). Owner-only (dir 0700, files 0600). For tuning MIVA's
turn-taking on real phone audio; delete them when done."""

from __future__ import annotations

import asyncio
import os
import wave
from datetime import UTC, datetime
from pathlib import Path


class CallRecorder:
    def __init__(self, directory: Path, session_id: str, in_rate: int, out_rate: int) -> None:
        self.dir, self.session_id, self.in_rate, self.out_rate = Path(directory), session_id, in_rate, out_rate
        self._caller, self._miva = bytearray(), bytearray()
        self.started = datetime.now(UTC)

    def caller(self, pcm: bytes) -> None:
        self._caller += pcm

    def miva(self, pcm: bytes) -> None:
        at = int(len(self._caller) / 2 * self.out_rate / self.in_rate) * 2  # the caller track's "now", at 24 kHz
        if len(self._miva) < at:
            self._miva += bytes(at - len(self._miva))
        self._miva += pcm

    async def save(self) -> list[Path]:
        return await asyncio.to_thread(self._save)

    def _save(self) -> list[Path]:
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        stem = f"{self.started.strftime('%Y%m%dT%H%M%SZ')}-{self.session_id}"
        out = []
        for name, data, rate in (("caller", self._caller, self.in_rate), ("miva", self._miva, self.out_rate)):
            path = self.dir / f"{stem}-{name}.wav"
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
                w.writeframes(bytes(data))
            os.chmod(path, 0o600)
            out.append(path)
        return out
