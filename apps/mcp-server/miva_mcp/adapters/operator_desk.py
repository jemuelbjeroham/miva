"""OperatorDesk adapter: the operator tools hand their work to the backend over HTTP (bearer MEET_BOT_TOKEN,
the shared service token). The backend decides severity, duplicates, routing and who is on call, in code.
Payloads are `miva_contracts.operator` models on both sides."""

from __future__ import annotations

from urllib.parse import quote

import httpx
from miva_config import Settings
from miva_contracts.console import (
    ActionRecord,
    ActionRecorded,
    CloseOutcome,
    CloseReviewRequest,
    CloseReviewRequestOutcome,
    MivaCloseRequest,
    RestartOutcome,
    RestartRequest,
    ResumePlanOutcome,
    ResumePlanRequest,
)
from miva_contracts.handoff import HandoffRequest, HandoffResult
from miva_contracts.incident import IncidentReport, IncidentReportOutcome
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
        self._slow_s = cfg.agents.troubleshooting_timeout_s + 15  # a handoff may wait for a whole plan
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

    async def report_incident(self, report: IncidentReport) -> IncidentReportOutcome:
        return IncidentReportOutcome.model_validate(
            await self._call("POST", "/sre/reports", json=report.model_dump(mode="json"))
        )

    async def handoff(self, req: HandoffRequest) -> HandoffResult:
        return HandoffResult.model_validate(
            await self._call("POST", "/handoff", json=req.model_dump(mode="json"), timeout=self._slow_s)
        )

    async def close_incident(self, incident_id: str, req: MivaCloseRequest) -> CloseOutcome:
        path = f"/incidents/{quote(incident_id, safe='')}/close-via-miva"
        return CloseOutcome.model_validate(await self._call("POST", path, json=req.model_dump(mode="json")))

    async def resume_plan(self, incident_id: str, req: ResumePlanRequest) -> ResumePlanOutcome:
        path = f"/incidents/{quote(incident_id, safe='')}/execution/resume"
        return ResumePlanOutcome.model_validate(await self._call("POST", path, json=req.model_dump(mode="json")))

    async def request_restart(self, incident_id: str, req: RestartRequest) -> RestartOutcome:
        path = f"/incidents/{quote(incident_id, safe='')}/execution/restart"
        return RestartOutcome.model_validate(await self._call("POST", path, json=req.model_dump(mode="json")))

    async def request_close(self, incident_id: str, req: CloseReviewRequest) -> CloseReviewRequestOutcome:
        path = f"/incidents/{quote(incident_id, safe='')}/close-review"
        out = await self._call("POST", path, json=req.model_dump(mode="json"))
        return CloseReviewRequestOutcome.model_validate(out)

    async def record_action(self, rec: ActionRecord) -> ActionRecorded:
        out = await self._call("POST", "/incidents/actions", json=rec.model_dump(mode="json"))
        return ActionRecorded.model_validate(out)

    async def aclose(self) -> None:
        await self._client.aclose()
