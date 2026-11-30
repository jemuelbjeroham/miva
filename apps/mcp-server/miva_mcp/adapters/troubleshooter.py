"""Troubleshooter adapter: the `troubleshoot` tool asks the backend's troubleshooting agent (POST /troubleshoot)
for a plan. Advice only: nothing in the plan runs."""

from __future__ import annotations

import httpx
from miva_config import Settings
from miva_contracts.incident import TroubleshootAdvice, TroubleshootRequest
from miva_observability import get_logger

log = get_logger(__name__)


class BackendTroubleshooter:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        headers = {"Authorization": f"Bearer {cfg.meet_bot_token.get_secret_value()}"} if cfg.meet_bot_token else {}
        timeout = cfg.agents.troubleshooting_timeout_s + 10
        self._client = client or httpx.AsyncClient(base_url=cfg.backend_url, headers=headers, timeout=timeout)

    async def troubleshoot(self, text: str, channel: str | None) -> TroubleshootAdvice:
        body = TroubleshootRequest(text=text, channel=channel).model_dump(mode="json")
        try:
            r = await self._client.post("/troubleshoot", json=body)
        except httpx.HTTPError as e:
            raise RuntimeError(f"the MIVA backend is unreachable ({type(e).__name__})") from e
        if r.status_code >= 400:
            raise RuntimeError(f"backend {r.status_code}: troubleshooting failed")
        advice = TroubleshootAdvice.model_validate(r.json())
        log.info("troubleshooting advice", extra={"source": advice.source, "past": len(advice.past_incidents)})
        return advice

    async def aclose(self) -> None:
        await self._client.aclose()
