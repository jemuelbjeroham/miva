"""A live meeting session: owns the browser page, the audio bridge and every parallel worker for one call.
All objects are built and wired in application.py (composition root); this class only runs them."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from miva_contracts import MeetingStatus
from miva_observability import bind_context
from playwright.async_api import Page

from .conversation.controller import ConversationController
from .core.bus import EventBus
from .core.supervisor import Supervisor, Worker
from .keyframes.store import KeyframeStore
from .meet.actions import MeetingActions
from .meet.audio.base import AudioBridge
from .meet.browser import BrowserSession
from .meet.chat import MeetChat
from .meet.join import JoinFlow
from .transcript.ledger import TranscriptLedger

log = logging.getLogger(__name__)


def new_session_id() -> str:
    return f"MEET-{uuid.uuid4().hex[:8]}"


@dataclass
class PageParts:
    """Components that need the live page (built by the composition root once the page exists)."""

    join: JoinFlow
    workers: dict[str, Worker] = field(default_factory=dict)
    chat: MeetChat | None = None
    actions: MeetingActions | None = None  # chat / invite / end, for the MCP server's MeetingRoom adapter


@dataclass
class SessionParts:
    bus: EventBus
    browser: BrowserSession
    bridge: AudioBridge
    ledger: TranscriptLedger
    keyframes: KeyframeStore
    controller: ConversationController
    workers: dict[str, Worker]
    wire_page: Callable[[Page], Awaitable[PageParts]]


class MeetingSession:
    def __init__(
        self,
        parts: SessionParts,
        *,
        meet_url: str,
        incident_id: str | None,
        session_id: str | None = None,
        on_page_closed: Callable[[MeetingSession], Awaitable[None]] | None = None,
    ) -> None:
        self.p = parts
        self.on_page_closed = on_page_closed  # the app leaves (and reports the call) when Meet closes under us
        self.meet_url, self.incident_id = meet_url, incident_id
        self.session_id = session_id or new_session_id()
        self.supervisor = Supervisor(self.session_id)
        self.page: Page | None = None
        self.page_parts: PageParts | None = None
        self.active = False

    async def start(self) -> None:
        with bind_context(session_id=self.session_id, incident_id=self.incident_id):
            await self.p.browser.__aenter__()
            try:
                ctx = self.p.browser.context
                assert ctx is not None
                await self.p.bridge.install(ctx)
                self.page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                self.page.on("close", lambda _page: self._page_closed())
                await self.p.bridge.attach(self.page)
                self.page_parts = await self.p.wire_page(self.page)
                for name, w in self.p.workers.items():  # start listeners BEFORE joining: no audio is lost
                    self.supervisor.start(name, w)
                await self.page_parts.join.join(self.meet_url)
                for name, w in self.page_parts.workers.items():
                    self.supervisor.start(name, w)
                self.active = True
                log.info("meeting session started", extra={"workers": self.supervisor.running})
            except BaseException:
                await self.stop()
                raise

    def _page_closed(self) -> None:
        """Meet's page closed (meeting ended, tab or browser closed): the session is over, end it properly."""
        if not self.active or self.on_page_closed is None:
            return
        log.warning("meeting page closed: ending the session", extra={"session_id": self.session_id})
        self._closing = asyncio.get_running_loop().create_task(self.on_page_closed(self))

    async def stop(self) -> None:
        with bind_context(session_id=self.session_id, incident_id=self.incident_id):
            self.active = False
            await self.p.controller.aclose()
            await self.supervisor.stop()
            if self.page_parts:
                try:
                    await self.page_parts.join.leave()
                except Exception:
                    log.warning("leave click failed", exc_info=True)
            await self.p.bridge.close()
            await self.p.browser.__aexit__(None, None, None)
            self.p.bus.close()
            log.info("meeting session stopped", extra={"utterances": len(self.p.ledger)})

    def status(self) -> MeetingStatus:
        return MeetingStatus(
            active=self.active,
            session_id=self.session_id,
            meet_url=self.meet_url,
            incident_id=self.incident_id,
            conversation_state=self.p.controller.state.state,
            workers=self.supervisor.running,
            utterances=len(self.p.ledger),
            keyframes=len(self.p.keyframes.latest(10_000)),
        )
