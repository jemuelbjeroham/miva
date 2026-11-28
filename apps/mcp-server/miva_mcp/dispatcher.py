"""The ONLY path from any agent to any tool. Enforces policy, approvals, limits, kill switch and audit."""

from __future__ import annotations

from collections import Counter

from miva_contracts import ActionRequest, ActionResult, Approval, RiskTier

from .audit import AuditLog
from .guardrails.approvals import ApprovalStore
from .guardrails.policy_engine import PolicyEngine
from .registry import ToolRegistry


class Dispatcher:
    def __init__(
        self,
        policy: PolicyEngine,
        registry: ToolRegistry,
        approvals: ApprovalStore,
        audit: AuditLog,
        actions_enabled: bool = True,
        max_actions_per_incident: int = 10,
    ) -> None:
        self.policy, self.registry, self.approvals, self.audit = policy, registry, approvals, audit
        self.actions_enabled = actions_enabled
        self.max_actions = max_actions_per_incident
        self._counts: Counter[str] = Counter()

    async def request(self, req: ActionRequest, readback: str = "") -> ActionResult:
        decision = self.policy.evaluate(req.tool)
        self.audit.record("request", req.model_dump(mode="json") | {"tier": decision.tier})

        if not decision.allowed:
            return self._deny(req, decision.reason)
        if decision.tier != RiskTier.READ_ONLY:
            if not self.actions_enabled:
                return self._deny(req, "kill switch: actions disabled")
            if self._counts[req.incident_id] >= self.max_actions:
                return self._deny(req, "action limit reached for incident")
        if decision.needs_approval:
            pending = self.approvals.create(req, readback or f"Run {req.tool}?", decision.approver_roles)
            return ActionResult(ok=False, tool=req.tool, status="pending_approval", pending=pending)
        return await self._run(req)

    async def approve(self, approval: Approval) -> ActionResult:
        req = self.approvals.consume(approval)  # raises ApprovalError if invalid
        self.audit.record("approved", {"token": approval.token, "speaker": approval.speaker.model_dump()})
        return await self._run(req)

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
        try:
            out = await fn(**req.args)
            self.audit.record("done", {"tool": req.tool, "incident_id": req.incident_id})
            return ActionResult(ok=True, tool=req.tool, output=out)
        except Exception as e:  # noqa: BLE001 - tool failures are data for the executor
            self.audit.record("error", {"tool": req.tool, "error": str(e)})
            return ActionResult(ok=False, tool=req.tool, error=str(e), status="done")

    def _deny(self, req: ActionRequest, reason: str) -> ActionResult:
        self.audit.record("denied", {"tool": req.tool, "reason": reason})
        return ActionResult(ok=False, tool=req.tool, error=reason, status="denied")
