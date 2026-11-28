"""Gemini Live responder. A session exists ONLY while the conversation is ENGAGED/ANNOUNCING:
connect on wake (in parallel with context assembly), close when the engaged window ends."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from google.genai import types
from miva_config import Settings

from ..genai import genai_client
from ..prompts import load_prompt
from .context import LiveContext

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ResponderEvent:
    kind: str  # "audio" | "interrupted" | "turn_complete" | "transcript"
    pcm: bytes = b""
    text: str = ""


class ResponderSession(Protocol):
    async def send_context(self, ctx: LiveContext) -> None: ...
    async def send_audio(self, pcm: bytes) -> None: ...
    def events(self) -> AsyncIterator[ResponderEvent]: ...
    async def close(self) -> None: ...


class Responder(Protocol):
    async def connect(self) -> ResponderSession: ...


class GeminiLiveResponder:
    def __init__(self, cfg: Settings) -> None:
        self.cfg = cfg

    def connect_config(self) -> types.LiveConnectConfig:
        return types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            system_instruction=load_prompt("voice"),
            input_audio_transcription=types.AudioTranscriptionConfig(custom_vocabulary=["MIVA"]),
            output_audio_transcription=types.AudioTranscriptionConfig(),
        )

    async def connect(self) -> ResponderSession:
        cm = genai_client(self.cfg).aio.live.connect(model=self.cfg.gemini_live_model, config=self.connect_config())
        session = await cm.__aenter__()
        return _LiveSession(cm, session, self.cfg.audio.sample_rate)


class _LiveSession:
    def __init__(self, cm, session, rate: int) -> None:
        self._cm, self._s, self._mime = cm, session, f"audio/pcm;rate={rate}"

    async def send_context(self, ctx: LiveContext) -> None:
        parts = [types.Part(text=ctx.to_text())]
        parts += [types.Part.from_bytes(data=jpg, mime_type="image/jpeg") for jpg in ctx.keyframes]
        await self._s.send_client_content(turns=types.Content(role="user", parts=parts), turn_complete=False)

    async def send_audio(self, pcm: bytes) -> None:
        await self._s.send_realtime_input(audio=types.Blob(data=pcm, mime_type=self._mime))

    async def events(self) -> AsyncIterator[ResponderEvent]:
        while True:
            async for msg in self._s.receive():
                sc = msg.server_content
                if sc is None:
                    continue
                if sc.interrupted:
                    yield ResponderEvent("interrupted")
                if sc.model_turn:
                    for p in sc.model_turn.parts or []:
                        if p.inline_data and p.inline_data.data:
                            yield ResponderEvent("audio", pcm=p.inline_data.data)
                if sc.output_transcription and sc.output_transcription.text:
                    yield ResponderEvent("transcript", text=sc.output_transcription.text)
                if sc.turn_complete:
                    yield ResponderEvent("turn_complete")

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self._cm.__aexit__(None, None, None)


async def connect_with_timeout(responder: Responder, timeout_s: float = 5.0) -> ResponderSession:
    return await asyncio.wait_for(responder.connect(), timeout_s)
