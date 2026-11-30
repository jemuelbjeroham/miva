"""Approval relay: a person's Approve / Reject on a console becomes an `Approval` for the MCP server.

Who approves comes from the transport: the console seat. Until seats sign in, the SRE console seat has the role in
`operator.sre_console_role` (config) and HIGH trust (one seat, one person). Speech never approves anything: this
is only reached from a console button (UI, or the voice agent relaying the card's click).
"""

from __future__ import annotations

import time

from miva_contracts import ActionResult, Approval, Speaker, SpeakerTrust
from miva_observability import get_logger

from .clients.mcp_internal import ApprovalGateway, ApprovalRefused

log = get_logger(__name__)


def console_seat(seat_id: str, role: str) -> Speaker:
    return Speaker(speaker_id=seat_id, display_name="SRE console", role=role, trust=SpeakerTrust.HIGH)


class ApprovalRelay:
    def __init__(self, gateway: ApprovalGateway, seat: Speaker) -> None:
        self.gateway, self.seat = gateway, seat

    async def decide(self, token: str, approved: bool) -> ActionResult:
        t0 = time.perf_counter()
        if not approved:
            known = await self.gateway.reject(token, self.seat.speaker_id)
            log.info("action rejected on the console", extra={"known": known})
            return ActionResult(ok=False, tool="?", status="rejected", error=None if known else "unknown token")
        try:
            res = await self.gateway.approve(Approval(token=token, speaker=self.seat, approved=True))
        except ApprovalRefused as e:
            log.warning("approval refused", extra={"reason": str(e)[:200]})
            return ActionResult(ok=False, tool="?", status="refused", error=str(e)[:300])
        log.info(
            "action approved on the console",
            extra={"tool": res.tool, "ok": res.ok, "ms": round((time.perf_counter() - t0) * 1000)},
        )
        return res
