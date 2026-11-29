"""MeetingRoom adapter: the voice agent owns the Meet browser, so in-call actions are HTTP calls to its
bearer-protected /meet/* routes. Payloads are `miva_contracts` models on both sides."""

from __future__ import annotations

import httpx
from miva_config import Settings
from miva_contracts import AddParticipantRequest, ChatSendRequest, MeetActionResult, ScreenShareRequest


class VoiceAgentMeetingRoom:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        headers = {"Authorization": f"Bearer {cfg.meet_bot_token.get_secret_value()}"} if cfg.meet_bot_token else {}
        self._client = client or httpx.AsyncClient(
            base_url=cfg.voice_agent_url, headers=headers, timeout=cfg.tools.voice_agent_timeout_s
        )

    async def _call(self, method: str, path: str, **kw) -> MeetActionResult:
        r = await self._client.request(method, path, **kw)
        if r.status_code == 409:
            raise RuntimeError("MIVA is not in a meeting right now")
        r.raise_for_status()
        return MeetActionResult.model_validate(r.json())

    async def send_chat(self, text: str) -> MeetActionResult:
        return await self._call("POST", "/meet/chat", json=ChatSendRequest(text=text).model_dump())

    async def share_screen_text(self, mode: str, focus: str | None) -> MeetActionResult:
        body = ScreenShareRequest(mode=mode, focus=focus).model_dump()
        return await self._call("POST", "/meet/chat/screen", json=body)

    async def read_chat(self, limit: int) -> MeetActionResult:
        return await self._call("GET", "/meet/chat", params={"limit": limit})

    async def add_participant(self, email: str) -> MeetActionResult:
        return await self._call("POST", "/meet/participants", json=AddParticipantRequest(email=email).model_dump())

    async def end_meeting(self) -> MeetActionResult:
        return await self._call("POST", "/meet/end")

    async def aclose(self) -> None:
        await self._client.aclose()
