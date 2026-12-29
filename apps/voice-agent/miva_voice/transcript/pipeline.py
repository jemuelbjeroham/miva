"""Transcription pipeline (runs in parallel with everything else in the session):

mix audio -> local VAD -> (speech only) streaming transcriber -> partials (wake check) + finals
          -> speaker attribution over [segment start, end] -> Utterance -> ledger

Idle meetings cost nothing: the transcriber connection opens on the first speech segment and closes after
`transcriber_idle_close_s` of silence."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque

from miva_contracts import Utterance

from ..audio.vad import SegmentAudio, SegmentEnded, SegmentStarted, VadSegmenter
from ..core.bus import EventBus, Subscription
from ..core.clock import Clock
from ..core.events import AudioChunk, PartialTranscript, SpeechSegment
from ..core.topics import PARTIAL
from ..diarization.attributor import SpeakerAttributor
from ..transcription.base import StreamingTranscriber, TranscriberStream
from .ledger import TranscriptLedger

log = logging.getLogger(__name__)


class TranscriptionPipeline:
    def __init__(
        self,
        *,
        audio: Subscription[AudioChunk],
        segmenter: VadSegmenter,
        transcriber: StreamingTranscriber,
        attributor: SpeakerAttributor,
        ledger: TranscriptLedger,
        bus: EventBus,
        clock: Clock,
        session_id: str,
        incident_id: str | None = None,
        idle_close_s: float = 20.0,
    ) -> None:
        self.audio, self.segmenter, self.transcriber = audio, segmenter, transcriber
        self.attributor, self.ledger, self.bus, self.clock = attributor, ledger, bus, clock
        self.session_id, self.incident_id, self.idle_close_s = session_id, incident_id, idle_close_s
        self._stream: TranscriberStream | None = None
        self._reader: asyncio.Task | None = None
        self._segments: deque[SpeechSegment] = deque()  # segments awaiting their final transcript
        self._text: dict[str, str] = {}
        self._last_speech = clock.monotonic()
        self._drained = asyncio.Event()
        self._drained.set()
        self._reopen_after = 0.0  # monotonic: earliest retry of a stream that failed mid-segment

    async def run(self) -> None:
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(self.audio.__anext__(), timeout=1.0)
                except TimeoutError:
                    await self._maybe_close_idle()
                    continue
                except StopAsyncIteration:
                    break
                for ev in self.segmenter.feed(chunk):
                    await self._on_vad(ev)
            for ev in self.segmenter.flush(self.clock.now()):
                await self._on_vad(ev)
            await self._drain()
        finally:
            await self._close_stream()

    async def _on_vad(self, ev) -> None:
        try:
            await self._handle_vad(ev)
        except Exception:
            # The socket died before the reader noticed (e.g. Gemini closed it with 1008). Drop it; the next
            # speech segment opens a fresh stream instead of MIVA going deaf for the rest of the call.
            log.exception("transcriber send failed; reopening on next speech")
            await self._close_stream()
            self._salvage()

    async def _handle_vad(self, ev) -> None:
        if isinstance(ev, SegmentStarted):
            stream = await self._ensure_stream()
            self._segments.append(ev.segment)
            self._drained.clear()
            self._text[ev.segment.segment_id] = ""
            await stream.begin_segment()
            await stream.send(ev.preroll)
        elif isinstance(ev, SegmentAudio) and self._stream:
            await self._stream.send(ev.pcm)
        elif isinstance(ev, SegmentAudio) and self.clock.monotonic() >= self._reopen_after:
            # The stream died mid-segment (Gemini's 1008) and what was heard so far was salvaged: carry on with the
            # rest of this speech on a fresh stream now, not only at the next pause (MIVA was deaf till then).
            self._reopen_after = self.clock.monotonic() + 2.0  # if opening fails, try again in 2 s, not every frame
            stream = await self._ensure_stream()
            self._reopen_after = 0.0
            self._segments.append(ev.segment)
            self._drained.clear()
            self._text[ev.segment.segment_id] = ""
            await stream.begin_segment()
            await stream.send(ev.pcm)
        elif isinstance(ev, SegmentEnded) and self._stream:
            self._last_speech = self.clock.monotonic()
            await self._stream.end_segment()

    async def _ensure_stream(self) -> TranscriberStream:
        if self._stream is None:
            self._stream = await self.transcriber.open()
            self._reader = asyncio.create_task(self._read(self._stream), name="transcript-results")
            log.info("transcriber opened")
        self._last_speech = self.clock.monotonic()
        return self._stream

    async def _read(self, stream: TranscriberStream) -> None:
        async for r in stream.results():
            if not self._segments:
                continue
            seg = self._segments[0]
            if r.text:
                prev = self._text.get(seg.segment_id, "")
                self._text[seg.segment_id] = r.text if r.is_final else _join(prev, r.text)
                self.bus.publish(
                    PARTIAL, PartialTranscript(seg.segment_id, self._text[seg.segment_id], self.clock.now())
                )
            if r.is_final and seg.end is not None:
                self._segments.popleft()
                self._finish(seg, self._text.pop(seg.segment_id, "").strip())
                if not self._segments:
                    self._drained.set()
        if stream is self._stream:  # results ended without us closing it: the server dropped the stream
            log.warning("transcriber stream ended unexpectedly; reopening on next speech")
            self._stream, self._reader = None, None
            self._salvage()
            with contextlib.suppress(Exception):
                await stream.close()

    def _salvage(self) -> None:
        """Keep what was heard of segments whose final will never arrive (their partial text, if any)."""
        while self._segments:
            seg = self._segments.popleft()
            self._finish(seg, self._text.pop(seg.segment_id, "").strip())
        self._drained.set()

    def _finish(self, seg: SpeechSegment, text: str) -> None:
        if not text:
            return
        end = seg.end or self.clock.now()
        a = self.attributor.attribute(seg.start, end)
        if a.reason != "single active speaker":
            log.info("speaker attribution", extra={"reason": a.reason, "coverage": round(a.coverage, 3)})
        self.ledger.append(
            Utterance(
                ts=seg.start,
                end_ts=end,
                speaker=a.speaker,
                text=text,
                source="meet",
                session_id=self.session_id,
                incident_id=self.incident_id,
                overlap=a.overlap,
                confidence=round(a.coverage, 3),
            )
        )

    async def _drain(self, within_s: float = 5.0) -> None:
        """On shutdown, give in-flight segments a moment to receive their final transcript."""
        if self._reader is None:
            return
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(within_s):
                await self._drained.wait()

    async def _maybe_close_idle(self) -> None:
        if self._stream and not self._segments and self.segmenter.current is None:
            if self.clock.monotonic() - self._last_speech >= self.idle_close_s:
                await self._close_stream()
                log.info("transcriber closed (idle)")

    async def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        if self._reader:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
            self._reader = None
        if stream:
            await stream.close()


def _join(a: str, b: str) -> str:
    """Interim results may be cumulative or incremental; handle both. Case may change between interims
    ("MIVA" -> "Miva, what"), so compare case-insensitively."""
    la, lb = a.lower(), b.lower()
    if not a or lb.startswith(la):
        return b
    if la.startswith(lb) or la.endswith(lb):
        return a
    return f"{a} {b}".strip()
