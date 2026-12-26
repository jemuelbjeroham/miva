"""Rolling audio buffer: always holds the last N seconds of meeting audio so that when someone says
"MIVA, ..." the words from the wake word onward can be handed to Gemini Live without being re-spoken."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta

from ..core.events import AudioChunk


class RollingAudioBuffer:
    def __init__(self, seconds: float, sample_rate: int = 16_000) -> None:
        self.max_s, self.rate = seconds, sample_rate
        self._chunks: deque[AudioChunk] = deque()
        self._dur = 0.0

    def append(self, chunk: AudioChunk) -> None:
        self._chunks.append(chunk)
        self._dur += chunk.duration_s
        while self._chunks and self._dur - self._chunks[0].duration_s >= self.max_s:
            self._dur -= self._chunks.popleft().duration_s

    @property
    def duration_s(self) -> float:
        return self._dur

    def since(self, ts: datetime, until: datetime | None = None) -> bytes:
        """PCM from `ts` (sample-accurate within the first chunk) to now, or to `until` when given."""
        out = bytearray()
        for c in self._chunks:
            end = c.ts + timedelta(seconds=c.duration_s)
            if end <= ts:
                continue
            if until is not None and c.ts >= until:
                break
            pcm = c.pcm
            if until is not None and end > until:
                pcm = pcm[: int((until - c.ts).total_seconds() * self.rate) * 2]
            if c.ts < ts:
                pcm = pcm[int((ts - c.ts).total_seconds() * self.rate) * 2 :]
            out += pcm
        return bytes(out)
