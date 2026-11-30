"""Simulated ticket system: a local store (JSONL, or memory) with ids T-1001, T-1002, ...

Stands in for Jira / ServiceNow until one is connected (config.py `ticketing.system`). It behaves like a real
system for MIVA: tickets persist across restarts, have a channel, a status and links to related tickets.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from miva_contracts.tickets import Ticket, TicketDraft, TicketQuery, TicketStatus
from miva_observability import get_logger

log = get_logger(__name__)
FIRST_ID = 1001


class TicketNotFound(LookupError):
    pass


class SimulatedTicketing:
    system = "simulated"

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._tickets: dict[str, Ticket] = {}
        self._lock = asyncio.Lock()
        if path is not None and path.exists():
            for line in path.read_text().splitlines():
                if line.strip():
                    t = Ticket.model_validate_json(line)
                    self._tickets[t.id] = t  # later lines are newer versions of the same ticket
            log.info("simulated tickets loaded", extra={"tickets": len(self._tickets)})

    def _next_id(self) -> str:
        nums = [int(i.split("-", 1)[1]) for i in self._tickets if i.startswith("T-") and i[2:].isdigit()]
        return f"T-{max(nums, default=FIRST_ID - 1) + 1}"

    async def _save(self, t: Ticket) -> None:
        self._tickets[t.id] = t
        if self.path is not None:
            line = t.model_dump_json() + "\n"
            await asyncio.to_thread(_append, self.path, line)

    async def create_ticket(self, draft: TicketDraft) -> Ticket:
        async with self._lock:
            t = Ticket(id=self._next_id(), system="simulated", **draft.model_dump())
            await self._save(t)
        log.info(
            "ticket created",
            extra={"ticket_id": t.id, "channel": t.channel, "priority": t.priority, "related": len(t.related)},
        )
        return t

    async def update_ticket(self, ticket_id: str, comment: str | None, status: TicketStatus | None) -> Ticket:
        async with self._lock:
            t = self._tickets.get(ticket_id)
            if t is None:
                raise TicketNotFound(f"no ticket {ticket_id}")
            stamp = datetime.now(UTC)
            desc = t.description + (f"\n\n[{stamp:%Y-%m-%d %H:%M} UTC] {comment}" if comment else "")
            t = t.model_copy(update={"description": desc[-4000:], "status": status or t.status, "updated_at": stamp})
            await self._save(t)
        log.info("ticket updated", extra={"ticket_id": ticket_id, "status": t.status, "comment": comment is not None})
        return t

    async def search_tickets(self, query: TicketQuery) -> list[Ticket]:
        words = (query.text or "").lower().split()
        found = [
            t
            for t in self._tickets.values()
            if (query.channel is None or t.channel == query.channel)
            and (not query.open_only or t.status == "open")
            and all(w in t.match_text().lower() for w in words)
        ]
        found.sort(key=lambda t: t.created_at, reverse=True)
        log.debug("tickets searched", extra={"channel": query.channel, "found": len(found)})
        return found[: query.limit]


def _append(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(line)


__all__ = ["SimulatedTicketing", "TicketNotFound"]
