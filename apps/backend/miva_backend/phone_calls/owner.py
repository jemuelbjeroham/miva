"""The owner's answer from the SRE console -> miva-wss (POST /phone/calls/{session_id}/owner-reply, bearer
PHONE_AUDIO_TOKEN). Who answered comes from the console session, never from a request body."""

from __future__ import annotations

import httpx
from miva_config import Settings
from miva_contracts.call_audio import CallDeskResult, OwnerReply


class OwnerReplies:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        tok = cfg.phone_audio_token.get_secret_value() if cfg.phone_audio_token else None
        self._client = client or httpx.AsyncClient(
            base_url=cfg.phone_audio.wss_url, headers={"Authorization": f"Bearer {tok}"} if tok else {}, timeout=5
        )

    async def send(self, session_id: str, reply: OwnerReply) -> CallDeskResult:
        try:
            r = await self._client.post(f"/phone/calls/{session_id}/owner-reply", json=reply.model_dump(mode="json"))
        except httpx.HTTPError as e:
            return CallDeskResult(ok=False, detail=f"miva-wss is unreachable ({type(e).__name__})")
        if r.status_code == 404:
            return CallDeskResult(ok=False, detail="that call has ended")
        if r.status_code >= 400:
            return CallDeskResult(ok=False, detail=f"miva-wss refused ({r.status_code})")
        return CallDeskResult.model_validate(r.json())

    async def aclose(self) -> None:
        await self._client.aclose()
