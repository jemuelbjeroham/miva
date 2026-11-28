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
        self._final_sent = True  # no segment open yet
        self._reader = asyncio.create_task(self._read(), name="transcriber-reader")

    async def begin_segment(self) -> None:
        self._final_sent = False
        await self._s.send_realtime_input(activity_start=types.ActivityStart())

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
                    # flag), then generation_complete. Emit exactly one final per segment.
                    it = sc.input_transcription
                    if it and it.text:
                        done = it.finished is not False and not self._final_sent
                        self._final_sent |= done
                        await self._q.put(TranscriptResult(it.text, done))
                    if (sc.generation_complete or sc.turn_complete) and not self._final_sent:
                        self._final_sent = True
                        await self._q.put(TranscriptResult("", True))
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
