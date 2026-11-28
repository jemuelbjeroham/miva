"""Audio bridge port: meeting audio in (published on the bus), MIVA's voice out."""

from __future__ import annotations

from typing import Protocol

from playwright.async_api import BrowserContext, Page


class AudioBridge(Protocol):
    async def install(self, context: BrowserContext) -> None:
        """Called before the Meet page is opened (init scripts, bindings, devices)."""

    async def attach(self, page: Page) -> None:
        """Called once the page exists."""

    async def play(self, pcm: bytes, sample_rate: int) -> None: ...
    async def flush(self) -> None: ...
    async def close(self) -> None: ...
