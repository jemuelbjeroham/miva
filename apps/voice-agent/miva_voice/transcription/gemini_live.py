"""Always-on listener: Gemini streaming transcription (`gemini_transcribe_live_model`), VAD-gated.

We disable server-side VAD and mark segments ourselves (activity_start / activity_end), so audio is only sent
while our local VAD hears speech. "MIVA" is passed as custom vocabulary to cut misrecognition.
NOTE: verify against the live model with `make voice-smoke` before relying on it; tests use a fake.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from google.genai import types
from miva_config import Settings

from ..genai import genai_client
from .base import TranscriberStream, TranscriptResult

log = logging.getLogger(__name__)


class GeminiLiveTranscriber:
    def __init__(self, cfg: Settings, vocabulary: list[str] | None = None) -> None:
        self.cfg = cfg
        self.vocabulary = vocabulary or ["MIVA"]

    def connect_config(self) -> types.LiveConnectConfig:
        return types.LiveConnectConfig(
            response_modalities=[types.Modality.TEXT],
            input_audio_transcription=types.AudioTranscriptionConfig(custom_vocabulary=self.vocabulary),
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)
            ),
        )

    async def open(self) -> TranscriberStream:
        cm = genai_client(self.cfg).aio.live.connect(
            model=self.cfg.gemini_transcribe_live_model, config=self.connect_config()
        )
        session = await cm.__aenter__()
        return _GeminiStream(cm, session, self.cfg.audio.sample_rate)


class _GeminiStream:
    def __init__(self, cm: contextlib.AbstractAsyncContextManager, session, rate: int) -> None:
        self._cm, self._s, self._mime = cm, session, f"audio/pcm;rate={rate}"
        self._q: asyncio.Queue[TranscriptResult | None] = asyncio.Queue()
        # Segments still waiting for their final. A count, not a flag: the next segment often begins before the
        # last one's final arrives (people keep talking), and a flag then lost that next final -> every final
        # after it came one segment late (MIVA woke only when someone spoke again; seen live 2026-12-29).
        self._pending = 0
        self._turn_final = False  # the server's current turn (one per segment, in order) has had its final
        self._turn_ended = False  # generation_complete seen; its turn_complete must not end the next turn
        self._reader = asyncio.create_task(self._read(), name="transcriber-reader")

    async def begin_segment(self) -> None:
        self._pending += 1
        await self._s.send_realtime_input(activity_start=types.ActivityStart())

    def _final(self, text: str) -> TranscriptResult:
        self._pending -= 1
        self._turn_final = True
        return TranscriptResult(text, True)

    async def send(self, pcm: bytes) -> None:
        await self._s.send_realtime_input(audio=types.Blob(data=pcm, mime_type=self._mime))

    async def end_segment(self) -> None:
        await self._s.send_realtime_input(activity_end=types.ActivityEnd())

    async def _read(self) -> None:
        try:
            while True:
                async for msg in self._s.receive():
                    sc = msg.server_content
                    if sc is None:
                        continue
                    if sc.interim_input_transcription and sc.interim_input_transcription.text:
                        await self._q.put(TranscriptResult(sc.interim_input_transcription.text, False))
                    # Observed (gemini-3.5-transcribe-live): cumulative interim_input_transcription while audio
                    # flows, then after activity_end one input_transcription with the full text (no `finished`
                    # flag), then generation_complete, then turn_complete. Exactly one final per segment, in order.
                    it = sc.input_transcription
                    if it and it.text:
                        final = it.finished is not False and not self._turn_final and self._pending > 0
                        await self._q.put(self._final(it.text) if final else TranscriptResult(it.text, False))
                    # The turn ends at generation_complete (or turn_complete if that is all that comes): a segment
                    # with nothing recognised still ends, and the next text belongs to the next segment.
                    ends = sc.generation_complete or (sc.turn_complete and not self._turn_ended)
                    if ends:
                        if not self._turn_final and self._pending > 0:
                            await self._q.put(self._final(""))
                        self._turn_final, self._turn_ended = False, True
                    if sc.turn_complete:
                        self._turn_ended = False
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("transcriber stream failed")
        finally:
            await self._q.put(None)

    async def results(self) -> AsyncIterator[TranscriptResult]:
        while (r := await self._q.get()) is not None:
            yield r

    async def close(self) -> None:
        self._reader.cancel()
        with contextlib.suppress(Exception):
            await self._cm.__aexit__(None, None, None)
