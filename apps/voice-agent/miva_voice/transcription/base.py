"""Transcriber ports. The pipeline only depends on these Protocols; Gemini adapters implement them."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from ..diarization.post_call import DiarizedSegment


@dataclass(frozen=True, slots=True)
class TranscriptResult:
    text: str
    is_final: bool  # final = the segment's transcript is complete; a non-empty final text is the whole segment
    # Exactly one final per segment. Partials may be cumulative or incremental.


class TranscriberStream(Protocol):
    """One streaming connection. Segments are delimited explicitly with begin/end (our VAD decides)."""

    async def begin_segment(self) -> None: ...
    async def send(self, pcm: bytes) -> None: ...
    async def end_segment(self) -> None: ...
    def results(self) -> AsyncIterator[TranscriptResult]: ...
    async def close(self) -> None: ...


class StreamingTranscriber(Protocol):
    async def open(self) -> TranscriberStream: ...


class BatchDiarizer(Protocol):
    """Recorded audio -> anonymous speaker-labelled segments (spk_1, spk_2, ...)."""

    async def diarize(self, wav: bytes, *, max_speakers: int = 8) -> list[DiarizedSegment]: ...
