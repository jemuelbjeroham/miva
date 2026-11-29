"""Backend -> voice agent / Meet bot client (the graph's voice + escalate nodes use this)."""

from __future__ import annotations

from urllib.parse import urlparse

import httpx
from miva_config import Settings
from miva_contracts import JoinRequest, MeetingStatus
from miva_observability import get_logger

log = get_logger(__name__)


class VoiceAgentClient:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.base = cfg.voice_agent_url.rstrip("/")
        tok = cfg.meet_bot_token.get_secret_value() if cfg.meet_bot_token else None
        self.headers = {"Authorization": f"Bearer {tok}"} if tok else {}
        self.http = client or httpx.AsyncClient(timeout=90)

    async def join(self, req: JoinRequest) -> MeetingStatus:
        log.info(
            "asking voice agent to join",
            extra={"incident_id": req.incident_id, "meet_host": urlparse(req.meet_url).netloc},
        )
        try:
            r = await self.http.post(f"{self.base}/join", json=req.model_dump(), headers=self.headers)
            r.raise_for_status()
        except httpx.HTTPError as e:
            log.warning("voice agent join failed", extra={"incident_id": req.incident_id, "error": repr(e)[:200]})
            raise
        status = MeetingStatus.model_validate(r.json())
        log.info("voice agent joined", extra={"incident_id": req.incident_id, "session_id": status.session_id})
        return status

    async def status(self) -> MeetingStatus:
        r = await self.http.get(f"{self.base}/status")
        r.raise_for_status()
        return MeetingStatus.model_validate(r.json())
