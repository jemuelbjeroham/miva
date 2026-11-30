"""Where the console chat keeps its conversation: the backend's `/conversations` (port + HTTP adapter).

The chat session creates the conversation, appends every turn, and asks for the context (compacted summary +
recent turns) before each model reply. The backend's compaction_agent folds older turns into the summary.
"""

from __future__ import annotations

import time
from typing import Protocol

import httpx
from miva_config import Settings
from miva_contracts.conversations import (
    ConsoleKind,
    ConversationContext,
    ConversationDetail,
    ConversationInfo,
    ConversationTurn,
    ConversationTurns,
    NewConversation,
)
from miva_observability import get_logger

log = get_logger(__name__)


class ConversationMissing(LookupError):
    """The backend has no such conversation (deleted, or a stale id from the browser)."""


class ConversationBackend(Protocol):
    async def create(self, console: ConsoleKind, seat: str) -> ConversationInfo: ...
    async def detail(self, conversation_id: str) -> ConversationDetail: ...
    async def context(self, conversation_id: str) -> ConversationContext: ...
    async def append(self, conversation_id: str, turns: list[ConversationTurn]) -> ConversationInfo: ...
    async def close(self, conversation_id: str) -> ConversationInfo: ...  # compaction agent: summary + description
    async def aclose(self) -> None: ...


class HttpConversations:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        headers = {"Authorization": f"Bearer {cfg.meet_bot_token.get_secret_value()}"} if cfg.meet_bot_token else {}
        self._client = client or httpx.AsyncClient(
            base_url=cfg.backend_url, headers=headers, timeout=cfg.chat.context_timeout_s
        )
        self._close_timeout_s = cfg.chat.reply_timeout_s  # closing runs the compaction agent (a model call)

    async def _call(self, method: str, path: str, body: dict | None = None, *, slow: bool = False) -> dict:
        t0 = time.perf_counter()
        kw = {"timeout": self._close_timeout_s} if slow else {}
        r = await self._client.request(method, path, json=body, **kw)
        if r.status_code == 404:
            raise ConversationMissing(path)
        r.raise_for_status()
        ms = round((time.perf_counter() - t0) * 1000)
        log.debug("conversation call", extra={"method": method, "path": path.split("/")[-1], "ms": ms})
        return r.json()

    async def create(self, console: ConsoleKind, seat: str) -> ConversationInfo:
        body = NewConversation(console=console, seat=seat).model_dump(mode="json")
        return ConversationInfo.model_validate(await self._call("POST", "/conversations", body))

    async def detail(self, conversation_id: str) -> ConversationDetail:
        return ConversationDetail.model_validate(await self._call("GET", f"/conversations/{conversation_id}"))

    async def context(self, conversation_id: str) -> ConversationContext:
        return ConversationContext.model_validate(await self._call("GET", f"/conversations/{conversation_id}/context"))

    async def append(self, conversation_id: str, turns: list[ConversationTurn]) -> ConversationInfo:
        body = ConversationTurns(turns=turns).model_dump(mode="json")
        path = f"/conversations/{conversation_id}/turns"
        return ConversationInfo.model_validate(await self._call("POST", path, body))

    async def close(self, conversation_id: str) -> ConversationInfo:
        path = f"/conversations/{conversation_id}/close"
        return ConversationInfo.model_validate(await self._call("POST", path, slow=True))

    async def aclose(self) -> None:
        await self._client.aclose()
