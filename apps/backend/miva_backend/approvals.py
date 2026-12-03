"""Approval relay: a person's Approve / Reject on a console becomes an `Approval` for the MCP server.

Who approves comes from the transport: the console seat. Until seats sign in, the SRE console seat has the role in
`operator.sre_console_role` (config) and HIGH trust (one seat, one person). Speech never approves anything: this
is only reached from a console button (UI, or the voice agent relaying the card's click).

`ApprovalWaiters`: the executor agent waits here for the decision on its own pending actions. The relay settles a
waiter with whatever the MCP server answered (the action's result, rejected, or refused: expired / wrong role).
"""

from __future__ import annotations

import asyncio
import contextlib
import time

from miva_contracts import ActionResult, Approval, Speaker, SpeakerTrust
from miva_observability import get_logger

from .clients.mcp_internal import ApprovalGateway, ApprovalRefused

log = get_logger(__name__)


def console_seat(seat_id: str, role: str) -> Speaker:
    return Speaker(speaker_id=seat_id, display_name="SRE console", role=role, trust=SpeakerTrust.HIGH)


class ApprovalWaiters:
    """Futures keyed by approval token, for actions the executor asked for (single process: the executor and the
    relay live in the same backend)."""

    def __init__(self) -> None:
        self.decided_by: dict[str, str] = {}  # token -> who decided (the console user)
        self._futures: dict[str, asyncio.Future[ActionResult]] = {}

    def expect(self, token: str) -> None:
        self._futures.setdefault(token, asyncio.get_running_loop().create_future())

    def known(self, token: str) -> bool:
        f = self._futures.get(token)
        return f is not None and not f.done()

    async def wait(self, token: str, timeout_s: float) -> ActionResult | None:
        """The decision, or None when nobody decided in time (the token expires on the MCP server)."""
        self.expect(token)
        try:
            return await asyncio.wait_for(asyncio.shield(self._futures[token]), max(0.0, timeout_s))
        except TimeoutError:
            return None
        finally:
            self._futures.pop(token, None)

    def settle(self, token: str, result: ActionResult) -> bool:
        f = self._futures.get(token)
        if f is None or f.done():
            return False
        f.set_result(result)
        return True

    def cancel_all(self) -> None:
        for f in self._futures.values():
            with contextlib.suppress(asyncio.InvalidStateError):
                f.cancel()


class ApprovalRelay:
    def __init__(self, gateway: ApprovalGateway, seat: Speaker, waiters: ApprovalWaiters | None = None) -> None:
        self.gateway, self.seat, self.waiters = gateway, seat, waiters

    async def decide(self, token: str, approved: bool, speaker: Speaker | None = None) -> ActionResult:
        """`speaker`: the signed-in person deciding (their name and approver role); the console seat without auth."""
        who = speaker or self.seat
        res = await self._decide(token, approved, who)
        if self.waiters is not None:
            self.waiters.decided_by[token] = who.display_name
            if self.waiters.settle(token, res):
                log.info("executor action decided", extra={"status": res.status, "ok": res.ok, "by": who.display_name})
        return res

    async def _decide(self, token: str, approved: bool, who: Speaker) -> ActionResult:
        t0 = time.perf_counter()
        if not approved:
            known = await self.gateway.reject(token, who.speaker_id)
            log.info("action rejected on the console", extra={"known": known})
            return ActionResult(ok=False, tool="?", status="rejected", error=None if known else "unknown token")
        try:
            res = await self.gateway.approve(Approval(token=token, speaker=who, approved=True))
        except ApprovalRefused as e:
            log.warning("approval refused", extra={"reason": str(e)[:200]})
            return ActionResult(ok=False, tool="?", status="refused", error=str(e)[:300])
        log.info(
            "action approved on the console",
            extra={
                "tool": res.tool,
                "ok": res.ok,
                "by": who.display_name,
                "role": who.role,
                "ms": round((time.perf_counter() - t0) * 1000),
            },  # fmt: skip
        )
        return res
