"""`CallDesk` adapter: miva-wss (the caller agent's service, voice agent's `miva_voice.phone`) over HTTP, bearer
PHONE_AUDIO_TOKEN. Payloads are `miva_contracts.call_audio` models on both sides."""

from __future__ import annotations

import httpx
from miva_config import Settings
from miva_contracts.call_audio import CallBrief, CallDeskResult, OwnerRequest, TakenMessage
from miva_observability import get_logger

log = get_logger(__name__)


class MivaWssCallDesk:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        tok = cfg.phone_audio_token.get_secret_value() if cfg.phone_audio_token else None
        self._client = client or httpx.AsyncClient(
            base_url=cfg.phone_audio.wss_url, headers={"Authorization": f"Bearer {tok}"} if tok else {}, timeout=10
        )

    async def _post(self, path: str, body: dict) -> CallDeskResult:
        try:
            r = await self._client.post(path, json=body)
        except httpx.HTTPError as e:
            raise RuntimeError(f"miva-wss (the caller agent) is unreachable: {type(e).__name__}") from e
        if r.status_code >= 400:
            detail = r.json().get("detail", r.reason_phrase) if "json" in r.headers.get("content-type", "") else ""
            raise RuntimeError(f"miva-wss refused ({r.status_code}): {str(detail)[:200]}")
        return CallDeskResult.model_validate(r.json())

    async def put_brief(self, brief: CallBrief) -> CallDeskResult:
        return await self._post("/phone/briefs", brief.model_dump(mode="json"))

    async def owner_request(self, req: OwnerRequest) -> CallDeskResult:
        return await self._post(f"/phone/calls/{req.session_id}/owner-request", req.model_dump(mode="json"))

    async def take_message(self, msg: TakenMessage) -> CallDeskResult:
        return await self._post(f"/phone/calls/{msg.session_id}/messages", msg.model_dump(mode="json"))

    async def aclose(self) -> None:
        await self._client.aclose()
