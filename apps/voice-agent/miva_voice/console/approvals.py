"""Human in the loop on the console: actions MIVA asked for that wait for a person's Approve / Reject.

When an MCP tool call comes back `pending_approval`, code (not the model):
  - remembers it for this console session and shows the approval card (`approval` frame);
  - tells Live to ask the person to approve it on the console (speech never approves);
  - when the card's button is clicked, relays the decision to the backend (POST /sre/approvals/{token}), which
    builds the approver from the console seat and asks the MCP server to run or drop the action;
  - reports the result on the card (`approval_result` frame) and to Live, and runs the caller's follow-up
    (e.g. the ticket card for create_ticket).
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from miva_contracts import ActionResult, PendingAction
from miva_contracts.voice import VoiceApprovalResultFrame
from miva_observability import get_logger

log = get_logger(__name__)
SAY = "To proceed, please approve it on the console."

OnDone = Callable[[ActionResult], Awaitable[None]]


class ApprovalBackend(Protocol):
    async def decide_approval(self, token: str, approved: bool, **kw: Any) -> ActionResult: ...


class ApprovalHooks(Protocol):
    async def approval_pending(self, pending: PendingAction) -> None: ...
    async def approval_result(self, result: VoiceApprovalResultFrame) -> None: ...
    async def announce(self, text: str) -> None: ...


@dataclass
class _Waiting:
    pending: PendingAction
    on_done: OnDone | None
    since: float


class ConsoleApprovals:
    def __init__(self, backend: ApprovalBackend, hooks: Callable[[], ApprovalHooks], *, principal=None) -> None:
        self.backend, self._hooks, self.principal = backend, hooks, principal
        self._waiting: dict[str, _Waiting] = {}

    def outstanding(self) -> list[PendingAction]:
        now = datetime.now(UTC)
        return [w.pending for w in self._waiting.values() if w.pending.expires_at > now]

    async def track(self, pending: PendingAction, on_done: OnDone | None = None) -> dict[str, Any]:
        """An action is waiting for approval: show the card; return what the model is told."""
        self._waiting[pending.token] = _Waiting(pending, on_done, time.monotonic())
        await self._hooks().approval_pending(pending)
        log.info(
            "approval card shown",
            extra={"tool": pending.request.tool, "tier": pending.risk_tier, "roles": pending.approver_roles},
        )
        return {
            "ok": False,
            "status": "pending_approval",
            "readback": pending.readback,
            "say": f"Tell the person what you are about to do, then: {SAY} Never say it is done until MIVA's "
            "system note says so. A spoken yes does not approve it.",
        }

    async def decide(self, token: str, approved: bool) -> None:
        """The person clicked Approve / Reject on the card."""
        w = self._waiting.pop(token, None)
        if w is None:
            log.warning("approval decision for an unknown card", extra={"approved": approved})
            return
        tool = w.pending.request.tool
        t0 = time.perf_counter()
        try:
            kw = {"act_as": self.principal} if self.principal is not None else {}
            res = await self.backend.decide_approval(token, approved, **kw)
        except Exception as e:  # noqa: BLE001 - the card must say it failed; nothing ran
            log.warning("approval relay failed", extra={"tool": tool, "error": type(e).__name__})
            res = ActionResult(ok=False, tool=tool, status="failed", error=f"could not reach MIVA ({type(e).__name__})")
        status, text = _outcome(tool, approved, res)
        log.info(
            "approval decided",
            extra={
                "tool": tool,
                "approved": approved,
                "status": status,
                "ms": round((time.perf_counter() - t0) * 1000),
            },
        )
        hooks = self._hooks()
        await hooks.approval_result(VoiceApprovalResultFrame(token=token, status=status, tool=tool, detail=text))
        if w.on_done is not None:
            await w.on_done(res if approved else ActionResult(ok=False, tool=tool, status="rejected"))
        await hooks.announce(text + " Tell the person in one sentence.")


def _outcome(tool: str, approved: bool, res: ActionResult) -> tuple[str, str]:
    if not approved:
        return "rejected", f"{tool} was rejected on the console. Nothing was done."
    if res.ok:
        return "done", f"{tool} was approved on the console and done."
    err = (res.error or res.status or "failed")[:200]
    if "expired" in err:
        return "expired", f"The approval for {tool} expired before it was approved. Nothing was done."
    return "failed", f"{tool} was approved but did not go through: {err}."
