"""In-page audio bridge (default; works on the Mac and in the VM). No OS audio devices needed:
remote WebRTC tracks are tapped inside the page and MIVA's voice is injected as the page's microphone.
Per-track audio also gives a second overlap signal for diarization (several streams active at once)."""

from __future__ import annotations

import base64
import logging
from datetime import UTC, datetime
from pathlib import Path

from playwright.async_api import BrowserContext, Page

from ...core.bus import EventBus
from ...core.events import MIX, AudioChunk
from ...core.topics import AUDIO_MIX, AUDIO_TRACK

log = logging.getLogger(__name__)
JS = (Path(__file__).parent / "page_bridge.js").read_text()


class PageAudioBridge:
    def __init__(self, bus: EventBus, sample_rate: int = 16_000) -> None:
        self.bus, self.rate = bus, sample_rate
        self.page: Page | None = None
        self.chunks_in = 0

    async def install(self, context: BrowserContext) -> None:
        await context.expose_binding("__mivaAudio", self._on_audio)
        await context.add_init_script(JS)

    async def attach(self, page: Page) -> None:
        self.page = page

    def _on_audio(self, _source: dict, source_id: str, data: str, started_ms: float) -> None:
        pcm = base64.b64decode(data)
        chunk = AudioChunk(source_id, pcm, self.rate, datetime.fromtimestamp(started_ms / 1000, UTC))
        self.chunks_in += 1
        self.bus.publish(AUDIO_MIX if source_id == MIX else AUDIO_TRACK, chunk)

    async def play(self, pcm: bytes, sample_rate: int) -> None:
        if self.page:
            await self.page.evaluate(
                "([d, r]) => window.__mivaPlay(d, r)", [base64.b64encode(pcm).decode(), sample_rate]
            )

    async def flush(self) -> None:
        if self.page:
            await self.page.evaluate("() => window.__mivaFlush && window.__mivaFlush()")

    async def state(self) -> dict:
        return await self.page.evaluate("() => window.__mivaState()") if self.page else {}

    async def close(self) -> None:
        self.page = None
