"""Backend -> voice agent / Meet bot client (the graph's voice + escalate nodes use this)."""

from __future__ import annotations

import httpx
from miva_config import Settings
from miva_contracts import JoinRequest, MeetingStatus


class VoiceAgentClient:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.base = cfg.voice_agent_url.rstrip("/")
        tok = cfg.meet_bot_token.get_secret_value() if cfg.meet_bot_token else None
        self.headers = {"Authorization": f"Bearer {tok}"} if tok else {}
        self.http = client or httpx.AsyncClient(timeout=90)

    async def join(self, req: JoinRequest) -> MeetingStatus:
        r = await self.http.post(f"{self.base}/join", json=req.model_dump(), headers=self.headers)
        r.raise_for_status()
        return MeetingStatus.model_validate(r.json())

    async def status(self) -> MeetingStatus:
        r = await self.http.get(f"{self.base}/status")
        r.raise_for_status()
        return MeetingStatus.model_validate(r.json())
