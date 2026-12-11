"""Internal HTTP routes, called only by the backend with `MCP_INTERNAL_TOKEN`.

These are deliberately NOT MCP tools: a model must never be able to approve, cancel or flip the kill switch.
`/internal/phone/controls` runs a person's own phone control from the SRE console (status, connect, disconnect):
the tool's function in the registry, audited with who pressed it (from the backend's session).
The backend resolves the approving `Speaker` from the transport (console seat / Meet participant roster),
never from model output.
"""

from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Header, HTTPException
from miva_contracts import ActionResult, Approval
from miva_contracts.phone import PhoneControlRequest
from miva_observability import get_logger

from .dispatcher import Dispatcher
from .guardrails.approvals import ApprovalError


def build_router(dispatcher: Dispatcher, internal_token: str) -> APIRouter:
    def require_token(authorization: str = Header(default="")) -> None:
        expected = f"Bearer {internal_token}"
        if not internal_token or not secrets.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="unauthorised")

    router = APIRouter(prefix="/internal", dependencies=[Depends(require_token)])

    @router.post("/approvals")
    async def approve(approval: Approval) -> ActionResult:
        try:
            return await dispatcher.approve(approval)
        except ApprovalError as e:
            get_logger(__name__).warning("approval refused", extra={"reason": str(e)})
            raise HTTPException(status_code=403, detail=str(e)) from e

    @router.post("/approvals/{token}/reject")
    def reject(token: str, by: str = "console:unverified") -> dict:
        return {"rejected": dispatcher.reject(token, by)}

    @router.post("/incidents/{incident_id}/cancel")
    def cancel(incident_id: str) -> dict:
        return {"cancelled": dispatcher.cancel_all(incident_id)}

    @router.post("/phone/controls")
    async def phone_control(req: PhoneControlRequest) -> ActionResult:
        return await dispatcher.run_for_person(req.tool, req.by)

    @router.get("/kill-switch")
    def kill_switch_state() -> dict:
        return {"actions_enabled": dispatcher.actions_enabled}

    @router.post("/kill-switch")
    def kill_switch(enabled: bool) -> dict:
        dispatcher.actions_enabled = not enabled
        return {"actions_enabled": dispatcher.actions_enabled}

    return router
