"""Single-use, expiring approval tokens bound to approver roles."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from miva_contracts import APPROVAL_TRUST, ActionRequest, Approval, PendingAction, RiskTier


class ApprovalError(Exception):
    pass


class ApprovalStore:
    def __init__(self, ttl_seconds: int = 30, clock=lambda: datetime.now(UTC)) -> None:
        self.ttl = timedelta(seconds=ttl_seconds)
        self.clock = clock
        self._pending: dict[str, PendingAction] = {}

    def create(
        self, req: ActionRequest, readback: str, roles: list[str], tier: RiskTier | None = None
    ) -> PendingAction:
        p = PendingAction(
            token=secrets.token_urlsafe(8),
            request=req,
            readback=readback,
            approver_roles=roles,
            expires_at=self.clock() + self.ttl,
            risk_tier=tier,
        )
        self._pending[p.token] = p
        return p

    def consume(self, approval: Approval) -> ActionRequest:
        p = self._pending.pop(approval.token, None)  # single use: removed even if invalid below
        if p is None:
            raise ApprovalError("unknown or already-used token")
        if self.clock() > p.expires_at:
            raise ApprovalError("token expired")
        if not approval.approved:
            raise ApprovalError("declined")
        if approval.speaker.trust not in APPROVAL_TRUST:
            raise ApprovalError(f"speaker identity trust '{approval.speaker.trust}' is too low to approve")
        if approval.speaker.role not in p.approver_roles:
            raise ApprovalError(f"speaker role '{approval.speaker.role}' cannot approve {p.request.tool}")
        return p.request

    def discard(self, token: str) -> PendingAction | None:
        """Rejected: forget the token (single use either way)."""
        return self._pending.pop(token, None)

    def cancel_incident(self, incident_id: str) -> int:
        doomed = [t for t, p in self._pending.items() if p.request.incident_id == incident_id]
        for t in doomed:
            del self._pending[t]
        return len(doomed)
