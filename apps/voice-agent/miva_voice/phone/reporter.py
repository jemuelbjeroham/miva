"""miva-wss -> backend: every call's console view and live transcript (POST /phone/calls/frames, service bearer
MEET_BOT_TOKEN). Batched every phone_audio.report_every_s; the latest state of a call / turn wins within a batch.
The backend stores them in Redis and streams them to the SRE console."""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol

import httpx
from miva_config import Settings
from miva_contracts.console import PhoneCallFrame, PhoneCallView, PhoneTranscriptLine

log = logging.getLogger(__name__)


class CallReporter(Protocol):
    def call(self, view: PhoneCallView) -> None: ...
    def line(self, line: PhoneTranscriptLine) -> None: ...


class MemoryReporter:
    """Keeps every frame (tests, and miva-wss without a backend)."""

    def __init__(self) -> None:
        self.frames: list[PhoneCallFrame] = []

    def call(self, view: PhoneCallView) -> None:
        self.frames.append(PhoneCallFrame(type="call", call=view))

    def line(self, line: PhoneTranscriptLine) -> None:
        self.frames.append(PhoneCallFrame(type="line", line=line))


class HttpCallReporter:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        tok = cfg.meet_bot_token.get_secret_value() if cfg.meet_bot_token else None
        self.every_s = cfg.phone_audio.report_every_s
        self._client = client or httpx.AsyncClient(
            base_url=cfg.backend_url, headers={"Authorization": f"Bearer {tok}"} if tok else {}, timeout=5
        )
        self._pending: dict[tuple, PhoneCallFrame] = {}
        self._wake = asyncio.Event()

    def call(self, view: PhoneCallView) -> None:
        self._put(("call", view.session_id), PhoneCallFrame(type="call", call=view))

    def line(self, line: PhoneTranscriptLine) -> None:
        self._put(("line", line.session_id, line.turn), PhoneCallFrame(type="line", line=line))

    def _put(self, key: tuple, frame: PhoneCallFrame) -> None:
        self._pending.pop(key, None)  # re-insert: keeps the order of the latest change
        self._pending[key] = frame
        self._wake.set()

    async def run(self) -> None:
        """Send batches until cancelled (miva-wss runs it as a background job)."""
        while True:
            await self._wake.wait()
            self._wake.clear()
            await asyncio.sleep(self.every_s)
            await self.flush()

    async def flush(self) -> None:
        if not self._pending:
            return
        batch, self._pending = list(self._pending.values()), {}
        body = [f.model_dump(mode="json") for f in batch]
        try:
            r = await self._client.post("/phone/calls/frames", json=body)
            r.raise_for_status()
        except httpx.HTTPError as e:
            log.warning("backend unreachable: call frames dropped", extra={"frames": len(body),
                                                                           "error": type(e).__name__})  # fmt: skip

    async def aclose(self) -> None:
        await self.flush()
        await self._client.aclose()
