"""Meeting actions the MCP server's MeetingRoom adapter invokes over HTTP (/meet/* routes in main.py).

One lock serialises them: each drives the same Meet page (panels, dialogs), and two at once would fight over it.
"""

from __future__ import annotations

import asyncio
import logging

from miva_contracts import MeetActionResult

from ..keyframes.redactor import Redactor
from ..keyframes.screen_reader import ScreenReader
from ..keyframes.store import KeyframeStore
from .chat import MeetChat
from .controls import MeetControls

log = logging.getLogger(__name__)


class MeetingActions:
    def __init__(
        self,
        chat: MeetChat,
        controls: MeetControls,
        keyframes: KeyframeStore,
        redactor: Redactor,
        reader: ScreenReader,
    ) -> None:
        self.chat, self.controls, self.keyframes = chat, controls, keyframes
        self.redactor, self.reader = redactor, reader
        self._lock = asyncio.Lock()

    async def send_chat(self, text: str) -> MeetActionResult:
        async with self._lock:
            posted = await self.chat.send(text)
        return MeetActionResult(ok=True, detail="posted in Meet chat", posted=posted)

    async def share_screen(self, mode: str, focus: str | None) -> MeetActionResult:
        latest = self.keyframes.latest(1)
        if not latest:
            return MeetActionResult(ok=False, detail="no shared screen captured yet: nobody is presenting")
        jpeg = await self.keyframes.load_for_export(latest[0], self.redactor)  # redacted before it leaves the host
        text = await self.reader.read(jpeg, mode=mode, focus=focus)
        if not text:
            return MeetActionResult(ok=False, detail="could not read the shared screen")
        label = "Shared screen (text)" if mode == "extract" else "Shared screen (summary)"
        async with self._lock:
            posted = await self.chat.send(f"{label}:\n{text}")
        return MeetActionResult(ok=True, detail=f"posted the screen {mode} in Meet chat", posted=posted)

    async def read_chat(self, limit: int) -> MeetActionResult:
        async with self._lock:
            msgs = await self.chat.read(limit)
        return MeetActionResult(ok=True, detail=f"{len(msgs)} chat messages", messages=msgs)

    async def add_participant(self, email: str) -> MeetActionResult:
        async with self._lock:
            detail = await self.controls.add_participant(email)
        return MeetActionResult(ok=True, detail=detail)

    async def end_meeting(self) -> MeetActionResult:
        async with self._lock:
            detail = await self.controls.end_meeting()
        return MeetActionResult(ok=True, detail=detail)
