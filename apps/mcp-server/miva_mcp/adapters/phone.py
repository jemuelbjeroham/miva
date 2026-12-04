"""`PhoneCaller` adapters for the `phone_call` tool.

- `CallerAgentPhone`: the caller agent service (apps/caller-agent) POST /calls, bearer MEET_BOT_TOKEN. It owns the
  phone directory and the Twilio account; this side only names people by email.
- `SimulatedPhone`: records the request and reports it accepted. Used when `caller.enabled` is False (the default),
  so tests and the demo never ring a phone.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
from miva_config import Settings
from miva_contracts.caller import PhoneCall, PhoneCallRequest, PhoneCallResult
from miva_observability import get_logger

log = get_logger(__name__)


class CallerAgentPhone:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        tok = cfg.meet_bot_token.get_secret_value() if cfg.meet_bot_token else None
        self._client = client or httpx.AsyncClient(
            base_url=cfg.caller_agent_url,
            headers={"Authorization": f"Bearer {tok}"} if tok else {},
            timeout=cfg.caller.request_timeout_s,
        )

    async def call(self, req: PhoneCallRequest) -> PhoneCallResult:
        try:
            r = await self._client.post("/calls", json=req.model_dump(mode="json"))
        except httpx.HTTPError as e:
            raise RuntimeError(f"the caller agent is unreachable: {type(e).__name__}") from e
        r.raise_for_status()
        return PhoneCallResult.model_validate(r.json())

    async def aclose(self) -> None:
        await self._client.aclose()


class SimulatedPhone:
    def __init__(self) -> None:
        self.requests: list[PhoneCallRequest] = []

    async def call(self, req: PhoneCallRequest) -> PhoneCallResult:
        self.requests.append(req)
        now = datetime.now(UTC)
        call = PhoneCall(
            call_id=f"CALL-{len(self.requests):010x}",
            incident_id=req.incident_id,
            state="reached",
            created_at=now,
            updated_at=now,
            detail="simulated: no phone rang",
        )
        log.info("phone call (simulated)", extra={"incident_id": req.incident_id, "people": len(req.people)})
        return PhoneCallResult(accepted=True, detail="simulated call (caller.enabled is off)", call=call)
