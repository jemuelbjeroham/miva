"""The ONLY path from any agent to any tool. Enforces, in order: which agent may call the tool (tool_access.yaml),
its risk tier (actions.yaml), kill switch, per-incident limits, approvals, then audit.

`req.requested_by` is the calling agent. It is set by the MCP endpoint the caller connected to, never by a model.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Awaitable, Callable

from miva_contracts import ActionRequest, ActionResult, Approval, RiskTier
from miva_observability import bind_context, get_logger

from .audit import AuditLog
from .guardrails.access import ToolAccess
from .guardrails.approvals import ApprovalStore
from .guardrails.policy_engine import PolicyEngine
from .registry import ToolRegistry

log = get_logger(__name__)


class Dispatcher:
    def __init__(
        self,
        policy: PolicyEngine,
        registry: ToolRegistry,
        approvals: ApprovalStore,
        audit: AuditLog,
        actions_enabled: bool = True,
        max_actions_per_incident: int = 10,
        *,
        access: ToolAccess | None = None,  # None only in unit tests of the other guardrails
        on_approved: Callable[[ActionRequest, ActionResult, Approval], Awaitable[None]] | None = None,
    ) -> None:
        self.policy, self.registry, self.approvals, self.audit = policy, registry, approvals, audit
        self.access = access
        self.on_approved = on_approved  # e.g. put the action on its incident (the backend's action log)
        self.actions_enabled = actions_enabled
        self.max_actions = max_actions_per_incident
        self._counts: Counter[str] = Counter()

    async def request(self, req: ActionRequest, readback: str = "") -> ActionResult:
        with bind_context(incident_id=req.incident_id):
            return await self._request(req, readback)

    async def _request(self, req: ActionRequest, readback: str) -> ActionResult:
        decision = self.policy.evaluate(req.tool)
        self.audit.record("request", req.model_dump(mode="json") | {"tier": decision.tier})

        if self.access is not None:
            access = self.access.check(req.requested_by, req.tool)
            if not access.allowed:
                return self._deny(req, access.reason)
        if not decision.allowed:
            return self._deny(req, decision.reason)
        if decision.tier != RiskTier.READ_ONLY:
            if not self.actions_enabled:
                return self._deny(req, "kill switch: actions disabled")
            if self._counts[req.incident_id] >= self.max_actions:
                return self._deny(req, "action limit reached for incident")
        roles = decision.approver_roles if decision.needs_approval else []
        agent_roles = self.access.action_approvers(req.requested_by) if self.access is not None else None
        if not roles and agent_roles and decision.tier != RiskTier.READ_ONLY:
            roles = agent_roles  # this agent is under human approval for every action
        if roles:
            pending = self.approvals.create(req, readback or _readback(req), roles, decision.tier)
            log.info(
                "approval requested",
                extra={"tool": req.tool, "agent": req.requested_by, "tier": decision.tier, "roles": roles},
            )
            return ActionResult(ok=False, tool=req.tool, status="pending_approval", pending=pending)
        return await self._run(req)

    async def approve(self, approval: Approval) -> ActionResult:
        req = self.approvals.consume(approval)  # raises ApprovalError if invalid
        self.audit.record("approved", {"token": approval.token, "speaker": approval.speaker.model_dump()})
        log.info(
            "action approved",
            extra={"tool": req.tool, "agent": req.requested_by, "approver_role": approval.speaker.role},
        )
        with bind_context(incident_id=req.incident_id):
            result = await self._run(req)
            if self.on_approved is not None:
                try:  # a record of what ran; never changes the result
                    await asyncio.wait_for(self.on_approved(req, result, approval), 5.0)
                except Exception as e:  # noqa: BLE001
                    log.warning("approved action not recorded", extra={"tool": req.tool, "error": repr(e)[:200]})
            return result

    async def run_for_person(self, tool: str, by: str, args: dict | None = None) -> ActionResult:
        """A person's own control on the SRE console (the phone controls' Connect / Disconnect): the person pressing
        it is the approval, so nothing waits for one. Reachable only through the internal route (never a model);
        audited with who pressed it. The kill switch stops MIVA's actions, not a person's own button."""
        req = ActionRequest(incident_id="console:phone-controls", tool=tool, args=args or {}, requested_by="person")
        self.audit.record("person", req.model_dump(mode="json") | {"by": by})
        log.info("person's control", extra={"tool": tool, "by": by})
        return await self._run(req)

    def reject(self, token: str, by: str) -> bool:
        """A person rejected the action: the token is dropped and nothing runs. False if it was unknown."""
        p = self.approvals.discard(token)
        self.audit.record("rejected", {"token": token, "by": by, "tool": p.request.tool if p else None})
        log.info("action rejected", extra={"tool": p.request.tool if p else None, "known": p is not None})
        return p is not None

    def cancel_all(self, incident_id: str, reason: str = "cancelled by speaker") -> int:
        n = self.approvals.cancel_incident(incident_id)
        self.audit.record("cancel", {"incident_id": incident_id, "count": n, "reason": reason})
        return n

    async def _run(self, req: ActionRequest) -> ActionResult:
        fn = self.registry.get(req.tool)
        if fn is None:
            return self._deny(req, "tool not registered")
        if self.policy.evaluate(req.tool).tier != RiskTier.READ_ONLY:
            self._counts[req.incident_id] += 1
        t0 = time.perf_counter()
        try:
            out = await fn(**req.args)
        except Exception as e:  # noqa: BLE001 - tool failures are data for the executor
            self.audit.record("error", {"tool": req.tool, "error": str(e)})
            log.warning(
                "tool failed",
                extra={"tool": req.tool, "agent": req.requested_by, "error": str(e)[:300], "ms": _ms(t0)},
            )
            return ActionResult(ok=False, tool=req.tool, error=str(e), status="done")
        self.audit.record("done", {"tool": req.tool, "incident_id": req.incident_id})
        log.info("tool done", extra={"tool": req.tool, "agent": req.requested_by, "ms": _ms(t0)})
        return ActionResult(ok=True, tool=req.tool, output=out)

    def _deny(self, req: ActionRequest, reason: str) -> ActionResult:
        self.audit.record("denied", {"tool": req.tool, "reason": reason})
        log.warning("tool denied", extra={"tool": req.tool, "agent": req.requested_by, "reason": reason})
        return ActionResult(ok=False, tool=req.tool, error=reason, status="denied")


def _readback(req: ActionRequest) -> str:
    args = ", ".join(f"{k}={v}" for k, v in req.args.items() if k not in ("requested_by", "reported_by"))
    return f"Run {req.tool}" + (f" ({args[:200]})" if args else "") + "?"


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
