"""Backend -> MCP server internal routes (`/internal/*`, bearer MCP_INTERNAL_TOKEN): approve / reject a pending
action. These are deliberately not MCP tools: no model can reach them. The approver (`Speaker`) is built by the
backend from the transport, never from model output."""

from __future__ import annotations

from typing import Protocol

import httpx
from miva_contracts import ActionResult, Approval
from miva_observability import get_logger

log = get_logger(__name__)


class ApprovalRefused(RuntimeError):
    """The MCP server refused the approval (expired, used, wrong role, low trust)."""


class ApprovalGateway(Protocol):
    async def approve(self, approval: Approval) -> ActionResult: ...
    async def reject(self, token: str, by: str) -> bool: ...


class MCPInternalClient:
    def __init__(self, base_url: str, token: str | None, timeout_s: float = 60.0, client=None) -> None:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._client = client or httpx.AsyncClient(base_url=base_url.rstrip("/"), headers=headers, timeout=timeout_s)

    async def approve(self, approval: Approval) -> ActionResult:
        r = await self._client.post("/internal/approvals", json=approval.model_dump(mode="json"))
        if r.status_code in (401, 403):
            detail = (
                r.json().get("detail", "") if r.headers.get("content-type", "").startswith("application/json") else ""
            )
            log.warning("approval refused by the MCP server", extra={"status": r.status_code, "reason": detail[:200]})
            raise ApprovalRefused(detail or f"refused ({r.status_code})")
        r.raise_for_status()
        return ActionResult.model_validate(r.json())

    async def reject(self, token: str, by: str) -> bool:
        r = await self._client.post(f"/internal/approvals/{token}/reject", params={"by": by})
        r.raise_for_status()
        return bool(r.json().get("rejected"))

    async def actions_enabled(self) -> bool:
        """The kill switch: True while MIVA may act (armed), False once someone pulled it."""
        r = await self._client.get("/internal/kill-switch", timeout=3.0)
        r.raise_for_status()
        return bool(r.json().get("actions_enabled"))

    async def aclose(self) -> None:
        await self._client.aclose()
