"""Local voice-activity detection (classical, no ML): decides *whether* someone is talking, never *who*.

`VadSegmenter` turns a chunk stream into speech segments with a minimum duration and a silence hangover,
so short clicks don't start segments and short pauses don't split sentences.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

import numpy as np

from ..core.events import AudioChunk, SpeechSegment
from .pcm import dbfs, to_float


class Vad(Protocol):
    def is_speech(self, frame: np.ndarray) -> bool: ...


class EnergyVad:
    def __init__(self, threshold_dbfs: float = -45.0) -> None:
        self.threshold = threshold_dbfs

    def is_speech(self, frame: np.ndarray) -> bool:
        return dbfs(frame) > self.threshold


@dataclass(slots=True, frozen=True)
class SegmentStarted:
    segment: SpeechSegment
    preroll: bytes  # audio from just before speech was confirmed


@dataclass(slots=True, frozen=True)
class SegmentAudio:
    segment: SpeechSegment
    pcm: bytes


@dataclass(slots=True, frozen=True)
class SegmentEnded:
    segment: SpeechSegment


VadEvent = SegmentStarted | SegmentAudio | SegmentEnded


class VadSegmenter:
    def __init__(
        self,
        vad: Vad,
        *,
        sample_rate: int = 16_000,
        frame_ms: int = 30,
        min_speech_ms: int = 240,
        hangover_ms: int = 600,
    ) -> None:
        self.vad, self.rate = vad, sample_rate
        self.frame_bytes = 2 * sample_rate * frame_ms // 1000
        self.frame_s = frame_ms / 1000
        self.min_frames = max(1, min_speech_ms // frame_ms)
        self.hang_frames = max(1, hangover_ms // frame_ms)
        self._buf = bytearray()
        self._buf_ts: datetime | None = None
        self._pending: list[tuple[datetime, bytes]] = []  # voiced frames not yet confirmed as speech
        self._silence = 0
        self.current: SpeechSegment | None = None

    def feed(self, chunk: AudioChunk) -> list[VadEvent]:
        if self._buf_ts is None or not self._buf:
            self._buf_ts = chunk.ts
        self._buf += chunk.pcm
        events: list[VadEvent] = []
        while len(self._buf) >= self.frame_bytes:
            frame = bytes(self._buf[: self.frame_bytes])
            del self._buf[: self.frame_bytes]
            ts = self._buf_ts
            self._buf_ts = ts + timedelta(seconds=self.frame_s)
            events += self._frame(ts, frame, chunk.source_id)
        return events

    def _frame(self, ts: datetime, frame: bytes, source_id: str) -> list[VadEvent]:
        voiced = self.vad.is_speech(to_float(frame))
        if self.current is None:
            if not voiced:
                self._pending.clear()
                return []
            self._pending.append((ts, frame))
            if len(self._pending) < self.min_frames:
                return []
            start = self._pending[0][0]
            seg = SpeechSegment(segment_id=f"SEG-{uuid.uuid4().hex[:8]}", source_id=source_id, start=start)
            pre = b"".join(f for _, f in self._pending)
            seg.pcm += pre
            self._pending.clear()
            self.current, self._silence = seg, 0
            return [SegmentStarted(seg, pre)]
        seg = self.current
        seg.pcm += frame
        self._silence = 0 if voiced else self._silence + 1
        out: list[VadEvent] = [SegmentAudio(seg, frame)]
        if self._silence >= self.hang_frames:
            seg.end = ts + timedelta(seconds=self.frame_s) - timedelta(seconds=self.frame_s * self._silence)
            self.current = None
            out.append(SegmentEnded(seg))
        return out

    def flush(self, now: datetime) -> list[VadEvent]:
        if self.current is None:
            return []
        seg, self.current = self.current, None
        seg.end = now
        return [SegmentEnded(seg)]
