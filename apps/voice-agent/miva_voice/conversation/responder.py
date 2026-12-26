"""Gemini Live responder. A session exists ONLY while the conversation is ENGAGED/ANNOUNCING:
connect on wake (in parallel with context assembly), close when the engaged window ends."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from google.genai import types
from miva_config import Settings

from ..genai import genai_client
from ..prompts import load_prompt
from .context import LiveContext
from .tools import ToolCall, ToolSpec

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ResponderEvent:
    kind: str  # "audio" | "interrupted" | "turn_complete" | "transcript" | "input_transcript" | "tool_call"
    pcm: bytes = b""
    text: str = ""
    calls: tuple[ToolCall, ...] = field(default_factory=tuple)


class ResponderSession(Protocol):
    async def send_context(self, ctx: LiveContext) -> None: ...
    async def send_text(self, text: str, *, respond: bool = False) -> None: ...
    async def send_audio(self, pcm: bytes) -> None: ...
    async def send_image(self, jpg: bytes) -> None: ...
    async def end_audio(self) -> None: ...
    async def send_tool_results(self, results: list[tuple[ToolCall, dict]]) -> None: ...
    def events(self) -> AsyncIterator[ResponderEvent]: ...
    async def close(self) -> None: ...


class Responder(Protocol):
    async def connect(
        self, tools: Sequence[ToolSpec] = (), *, prompt: str = "voice", instructions: str = "", vad: Any = None
    ) -> ResponderSession: ...


class GeminiLiveResponder:
    def __init__(self, cfg: Settings) -> None:
        self.cfg = cfg

    def connect_config(
        self, tools: Sequence[ToolSpec] = (), prompt: str = "voice", instructions: str = "", vad: Any = None
    ) -> types.LiveConnectConfig:
        """`instructions`: per-session text appended to the prompt (e.g. a phone call's brief), built by code.
        `vad`: turn-taking settings (vad_start_sensitivity, vad_end_sensitivity, vad_silence_ms, vad_prefix_ms), e.g.
        phone_audio for a phone line; None keeps Gemini's defaults."""
        decls = [
            types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters)
            for t in tools
        ]
        return types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.cfg.gemini_live_voice)
                )
            ),
            system_instruction=load_prompt(prompt) + (f"\n\n{instructions}" if instructions else ""),
            input_audio_transcription=types.AudioTranscriptionConfig(custom_vocabulary=["MIVA"]),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            tools=[types.Tool(function_declarations=decls)] if decls else None,
            realtime_input_config=realtime_input(vad) if vad is not None else None,
        )

    async def connect(
        self,
        tools: Sequence[ToolSpec] = (),
        *,
        prompt: str = "voice",
        instructions: str = "",
        vad: Any = None,
        model: str | None = None,
        manual_activity: bool = False,
    ) -> ResponderSession:
        """`model`: another Live model for this session (phone calls: phone_audio.gemini_model). `manual_activity`:
        Gemini's own VAD off; the caller sends activity_start / activity_end (MIVA's turn-taking, miva-turn)."""
        config = self.connect_config(tools, prompt, instructions, vad)
        if manual_activity:
            config.realtime_input_config = types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)
            )
        cm = genai_client(self.cfg).aio.live.connect(model=model or self.cfg.gemini_live_model, config=config)
        session = await cm.__aenter__()
        return _LiveSession(cm, session, self.cfg.audio.sample_rate)


def realtime_input(vad: Any) -> types.RealtimeInputConfig:
    """Gemini Live's automatic turn-taking, tuned (a person starting to speak still interrupts MIVA)."""
    start = {"low": types.StartSensitivity.START_SENSITIVITY_LOW, "high": types.StartSensitivity.START_SENSITIVITY_HIGH}
    end = {"low": types.EndSensitivity.END_SENSITIVITY_LOW, "high": types.EndSensitivity.END_SENSITIVITY_HIGH}
    return types.RealtimeInputConfig(
        automatic_activity_detection=types.AutomaticActivityDetection(
            disabled=False,
            start_of_speech_sensitivity=start[vad.vad_start_sensitivity],
            end_of_speech_sensitivity=end[vad.vad_end_sensitivity],
            prefix_padding_ms=vad.vad_prefix_ms,
            silence_duration_ms=vad.vad_silence_ms,
        ),
        activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
    )


class _LiveSession:
    def __init__(self, cm, session, rate: int) -> None:
        self._cm, self._s, self._mime = cm, session, f"audio/pcm;rate={rate}"

    async def send_context(self, ctx: LiveContext) -> None:
        parts = [types.Part(text=ctx.to_text())]
        parts += [types.Part.from_bytes(data=jpg, mime_type="image/jpeg") for jpg in ctx.keyframes]
        await self._s.send_client_content(turns=types.Content(role="user", parts=parts), turn_complete=False)

    async def send_text(self, text: str, *, respond: bool = False) -> None:
        """A text turn: context (respond=False) or something MIVA must now say (respond=True)."""
        await self._s.send_client_content(
            turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=respond
        )

    async def send_audio(self, pcm: bytes) -> None:
        await self._s.send_realtime_input(audio=types.Blob(data=pcm, mime_type=self._mime))

    async def send_image(self, jpg: bytes) -> None:
        """A screen-share frame while the session is open (Live's realtime video input)."""
        await self._s.send_realtime_input(video=types.Blob(data=jpg, mime_type="image/jpeg"))

    async def end_audio(self) -> None:
        """Push-to-talk released: the speaker's turn is over."""
        await self._s.send_realtime_input(audio_stream_end=True)

    async def activity_start(self) -> None:
        """Manual turn-taking: the other person started speaking (their turn begins)."""
        await self._s.send_realtime_input(activity_start=types.ActivityStart())

    async def activity_end(self) -> None:
        """Manual turn-taking: their turn is over: Gemini answers now."""
        await self._s.send_realtime_input(activity_end=types.ActivityEnd())

    async def send_tool_results(self, results: list[tuple[ToolCall, dict]]) -> None:
        await self._s.send_tool_response(
            function_responses=[types.FunctionResponse(id=c.id, name=c.name, response=r) for c, r in results]
        )

    async def events(self) -> AsyncIterator[ResponderEvent]:
        while True:
            async for msg in self._s.receive():
                if msg.tool_call and msg.tool_call.function_calls:
                    calls = tuple(
                        ToolCall(fc.id or "", fc.name or "", dict(fc.args or {})) for fc in msg.tool_call.function_calls
                    )
                    yield ResponderEvent("tool_call", calls=calls)
                sc = msg.server_content
                if sc is None:
                    continue
                if sc.interrupted:
                    yield ResponderEvent("interrupted")
                if sc.model_turn:
                    for p in sc.model_turn.parts or []:
                        if p.inline_data and p.inline_data.data:
                            yield ResponderEvent("audio", pcm=p.inline_data.data)
                if sc.input_transcription and sc.input_transcription.text:
                    yield ResponderEvent("input_transcript", text=sc.input_transcription.text)
                if sc.output_transcription and sc.output_transcription.text:
                    yield ResponderEvent("transcript", text=sc.output_transcription.text)
                if sc.turn_complete:
                    yield ResponderEvent("turn_complete")

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self._cm.__aexit__(None, None, None)


async def connect_with_timeout(
    responder: Responder, tools: Sequence[ToolSpec] = (), timeout_s: float = 5.0
) -> ResponderSession:
    return await asyncio.wait_for(responder.connect(tools), timeout_s)
