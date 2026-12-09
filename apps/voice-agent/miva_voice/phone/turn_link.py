"""miva-wss -> miva-turn: one socket per call (`phone_audio.turn_url`, bearer PHONE_AUDIO_TOKEN). The caller's audio
goes out (16 kHz mono s16le); `TurnEvent`s come back (speech_start / speech_end / turn_end / turn_hold).
Used only by the gemini voice; the openai voice has its own turn detection."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from typing import Protocol

from miva_contracts.call_audio import TurnEvent

log = logging.getLogger(__name__)


class TurnLink(Protocol):
    async def send(self, pcm: bytes) -> None: ...
    def events(self) -> AsyncIterator[TurnEvent]: ...
    async def close(self) -> None: ...


class WsTurnLink:
    def __init__(self, ws) -> None:
        self.ws = ws

    @classmethod
    async def open(cls, url: str, token: str | None, timeout_s: float = 2.0) -> WsTurnLink:
        from websockets.asyncio.client import connect

        headers = {"Authorization": f"Bearer {token}"} if token else {}
        ws = await asyncio.wait_for(connect(url, additional_headers=headers, open_timeout=timeout_s,
                                            max_size=1 << 16, ping_interval=10), timeout_s + 1)  # fmt: skip
        return cls(ws)

    async def send(self, pcm: bytes) -> None:
        await self.ws.send(pcm)

    async def events(self) -> AsyncIterator[TurnEvent]:
        async for msg in self.ws:
            if isinstance(msg, str):
                yield TurnEvent.model_validate_json(msg)

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.ws.close()
