"""Binds adapters to tool names in the registry. The dispatcher is the only caller of these functions:
each takes the tool's validated args and returns a JSON-safe dict (the `ActionResult.output`)."""

from __future__ import annotations

from dataclasses import dataclass

from miva_contracts import CreateMeetingRequest

from .adapters.interfaces import MeetingRoom, MeetingScheduler, Ticketing, WebSearch
from .registry import ToolRegistry

# Tool names, shared with tools.py (MCP declarations) and policies/actions.yaml.
WEB_SEARCH = "web_search"
WEB_SEARCH_WITH_CONTENT = "web_search_with_content"
MEET_CHAT_SEND = "meet_chat_send"
MEET_CHAT_SHARE_SCREEN = "meet_chat_share_screen"
MEET_CHAT_READ = "meet_chat_read"
MEET_ADD_PARTICIPANT = "meet_add_participant"
MEET_END = "meet_end"
MEETING_CREATE = "meeting_create"
TICKET_CREATE = "ticket_create"
TICKET_UPDATE = "ticket_update"
TICKET_SEARCH = "ticket_search"


@dataclass
class MivaAdapters:
    web: WebSearch | None = None  # None: tool not configured (missing key) -> the tool reports it
    room: MeetingRoom | None = None
    scheduler: MeetingScheduler | None = None
    tickets: Ticketing | None = None


def _need(adapter, what: str):
    if adapter is None:
        raise RuntimeError(f"{what} is not configured on the MCP server")
    return adapter


def bind_miva_tools(registry: ToolRegistry, a: MivaAdapters) -> None:
    async def web_search(query: str, max_results: int = 5) -> dict:
        res = await _need(a.web, "web search").search(query, max_results=max_results, with_content=False)
        return res.model_dump(mode="json")

    async def web_search_with_content(query: str, max_results: int = 3) -> dict:
        res = await _need(a.web, "web search").search(query, max_results=max_results, with_content=True)
        return res.model_dump(mode="json")

    async def meet_chat_send(text: str) -> dict:
        return (await _need(a.room, "the meeting room").send_chat(text)).model_dump(mode="json")

    async def meet_chat_share_screen(mode: str = "extract", focus: str | None = None) -> dict:
        return (await _need(a.room, "the meeting room").share_screen_text(mode, focus)).model_dump(mode="json")

    async def meet_chat_read(limit: int = 20) -> dict:
        return (await _need(a.room, "the meeting room").read_chat(limit)).model_dump(mode="json")

    async def meet_add_participant(email: str) -> dict:
        return (await _need(a.room, "the meeting room").add_participant(email)).model_dump(mode="json")

    async def meet_end() -> dict:
        return (await _need(a.room, "the meeting room").end_meeting()).model_dump(mode="json")

    async def meeting_create(**kw) -> dict:
        req = CreateMeetingRequest.model_validate(kw)
        return (await _need(a.scheduler, "Google Calendar").create_meeting(req)).model_dump(mode="json")

    async def ticket_create(title: str, description: str = "", priority: str = "medium") -> dict:
        return await _need(a.tickets, "ticketing").create_ticket(title, description, priority)

    async def ticket_update(ticket_id: str, comment: str | None = None, status: str | None = None) -> dict:
        return await _need(a.tickets, "ticketing").update_ticket(ticket_id, comment, status)

    async def ticket_search(query: str, limit: int = 10) -> dict:
        return await _need(a.tickets, "ticketing").search_tickets(query, limit)

    for name, fn in {
        WEB_SEARCH: web_search,
        WEB_SEARCH_WITH_CONTENT: web_search_with_content,
        MEET_CHAT_SEND: meet_chat_send,
        MEET_CHAT_SHARE_SCREEN: meet_chat_share_screen,
        MEET_CHAT_READ: meet_chat_read,
        MEET_ADD_PARTICIPANT: meet_add_participant,
        MEET_END: meet_end,
        MEETING_CREATE: meeting_create,
        TICKET_CREATE: ticket_create,
        TICKET_UPDATE: ticket_update,
        TICKET_SEARCH: ticket_search,
    }.items():
        registry.register(name, fn)
