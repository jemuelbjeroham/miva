"""Ticket system access for the backend, through the MCP server (agent `backend`): search, create, comment, close.

The only place that turns ticket tool results into `Ticket` contracts. A failed tool call raises `TicketError`
with the dispatcher's reason, so the caller can say "no ticket" instead of inventing one.
"""

from __future__ import annotations

from miva_contracts.tickets import Ticket, TicketDraft, TicketList, TicketQuery
from miva_observability import get_logger

from ..clients.mcp import ToolCaller

log = get_logger(__name__)


class TicketError(RuntimeError):
    pass


class TicketGateway:
    def __init__(self, tools: ToolCaller) -> None:
        self.tools = tools

    async def _call(self, tool: str, incident_id: str, args: dict) -> dict:
        res = await self.tools.call(tool, incident_id, args)
        if not res.ok:
            log.warning("ticket tool failed", extra={"tool": tool, "status": res.status, "error": res.error})
            raise TicketError(f"{tool}: {res.error or res.status}")
        return res.output

    async def open_on_channel(self, incident_id: str, channel: str, limit: int = 20) -> list[Ticket]:
        q = TicketQuery(channel=channel, open_only=True, limit=limit)
        out = TicketList.model_validate(await self._call("ticket_search", incident_id, q.model_dump(mode="json")))
        log.info("open tickets on channel", extra={"channel": channel, "count": len(out.tickets)})
        return out.tickets

    async def create(self, draft: TicketDraft) -> Ticket:
        args = draft.model_dump(mode="json", exclude={"incident_id"})
        t = Ticket.model_validate(await self._call("ticket_create", draft.incident_id or "-", args))
        log.info("ticket raised", extra={"ticket_id": t.id, "system": t.system, "related": len(t.related)})
        return t

    async def comment(self, incident_id: str, ticket_id: str, text: str) -> Ticket:
        out = await self._call("ticket_update", incident_id, {"ticket_id": ticket_id, "comment": text[:4000]})
        log.info("ticket commented", extra={"ticket_id": ticket_id})
        return Ticket.model_validate(out)

    async def close(self, incident_id: str, ticket_id: str, text: str) -> Ticket:
        """Close the ticket with a last comment (the incident was closed by a person)."""
        args = {"ticket_id": ticket_id, "comment": text[:4000], "status": "closed"}
        out = await self._call("ticket_update", incident_id, args)
        log.info("ticket closed", extra={"ticket_id": ticket_id})
        return Ticket.model_validate(out)
