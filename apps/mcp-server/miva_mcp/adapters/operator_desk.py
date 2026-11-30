"""OperatorDesk adapter: the operator tools hand their work to the backend over HTTP (bearer MEET_BOT_TOKEN,
the shared service token). The backend decides severity, duplicates, routing and who is on call, in code.
Payloads are `miva_contracts.operator` models on both sides."""

from __future__ import annotations

import httpx
from miva_config import Settings
from miva_contracts.operator import (
    BridgeRequest,
    BridgeResult,
    ChannelLogs,
    OnCallPageRequest,
    OnCallPageResult,
    OperatorReport,
    ReportOutcome,
)
from miva_observability import get_logger

log = get_logger(__name__)


class BackendOperatorDesk:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        headers = {"Authorization": f"Bearer {cfg.meet_bot_token.get_secret_value()}"} if cfg.meet_bot_token else {}
        self._client = client or httpx.AsyncClient(
            base_url=cfg.backend_url, headers=headers, timeout=cfg.operator.desk_timeout_s
        )

    async def _call(self, method: str, path: str, **kw) -> dict:
        try:
            r = await self._client.request(method, path, **kw)
        except httpx.HTTPError as e:
            log.warning("backend unreachable", extra={"path": path, "error": type(e).__name__})
            raise RuntimeError(f"the MIVA backend is unreachable ({type(e).__name__})") from e
        if r.status_code >= 400:
            detail = ""
            try:
                detail = str(r.json().get("detail", ""))[:200]
            except ValueError:
                pass
            log.warning("backend refused", extra={"path": path, "status": r.status_code})
            raise RuntimeError(f"backend {r.status_code}: {detail or 'request failed'}")
        return r.json()

    async def channel_logs(self, channel: str, minutes: float, limit: int) -> ChannelLogs:
        out = await self._call("GET", f"/channels/{channel}/logs", params={"minutes": minutes, "limit": limit})
        return ChannelLogs.model_validate(out)

    async def submit_report(self, report: OperatorReport) -> ReportOutcome:
        return ReportOutcome.model_validate(
            await self._call("POST", "/operator/reports", json=report.model_dump(mode="json"))
        )

    async def page_oncall(self, req: OnCallPageRequest) -> OnCallPageResult:
        return OnCallPageResult.model_validate(
            await self._call("POST", "/operator/oncall", json=req.model_dump(mode="json"))
        )

    async def open_bridge(self, req: BridgeRequest) -> BridgeResult:
        return BridgeResult.model_validate(
            await self._call("POST", "/operator/bridge", json=req.model_dump(mode="json"))
        )

    async def aclose(self) -> None:
        await self._client.aclose()
