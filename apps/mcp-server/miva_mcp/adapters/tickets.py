"""Ticketing placeholder. The tools, policies and contracts exist so MIVA can be wired end to end, but no
ticket system is connected yet: every call fails with a clear message, so MIVA never claims a ticket exists.

TODO: implement `Ticketing` (interfaces.py) against the chosen ticket system and register it in main.py.
"""

from __future__ import annotations

NOT_CONNECTED = "ticketing is not connected yet (placeholder): no ticket was created, changed or found"


class PlaceholderTicketing:
    async def create_ticket(self, title: str, description: str, priority: str) -> dict:
        raise NotImplementedError(NOT_CONNECTED)

    async def update_ticket(self, ticket_id: str, comment: str | None, status: str | None) -> dict:
        raise NotImplementedError(NOT_CONNECTED)

    async def search_tickets(self, query: str, limit: int) -> dict:
        raise NotImplementedError(NOT_CONNECTED)
