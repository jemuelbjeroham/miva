"""Caller agent -> backend: what happened on a call goes on the incident's timeline and MIVA's activity feed
(POST {backend_url}/calls/events, bearer MEET_BOT_TOKEN like the other MIVA services). Best effort: a backend that
is down never stops a call."""

from __future__ import annotations

from typing import Protocol

import httpx
from miva_config import Settings
from miva_contracts.caller import PhoneCall, PhoneCallEvent
from miva_observability import get_logger

log = get_logger(__name__)


class CallReporter(Protocol):
    async def report(self, call: PhoneCall, message: str) -> None: ...

    async def aclose(self) -> None: ...


class NullReporter:
    async def report(self, call: PhoneCall, message: str) -> None:
        return None

    async def aclose(self) -> None:
        return None


class HttpCallReporter:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        tok = cfg.meet_bot_token.get_secret_value() if cfg.meet_bot_token else None
        self._client = client or httpx.AsyncClient(
            base_url=cfg.backend_url,
            headers={"Authorization": f"Bearer {tok}"} if tok else {},
            timeout=cfg.caller.request_timeout_s,
        )

    async def report(self, call: PhoneCall, message: str) -> None:
        body = PhoneCallEvent(call=call, message=message[:300]).model_dump(mode="json")
        try:
            r = await self._client.post("/calls/events", json=body)
            r.raise_for_status()
        except httpx.HTTPError as e:
            log.warning(
                "call event not delivered to the backend", extra={"call_id": call.call_id, "error": repr(e)[:200]}
            )

    async def aclose(self) -> None:
        await self._client.aclose()
