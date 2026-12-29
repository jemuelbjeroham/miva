"""Binds adapters to tool names in the registry. The dispatcher is the only caller of these functions:
each takes the tool's validated args and returns a JSON-safe dict (the `ActionResult.output`)."""

from __future__ import annotations

from dataclasses import dataclass

from miva_contracts import CreateMeetingRequest
from miva_contracts.caller import PhoneCallRequest
from miva_contracts.console import CloseReviewRequest, MivaCloseRequest, RestartRequest, ResumePlanRequest
from miva_contracts.handoff import HandoffRequest
from miva_contracts.incident import IncidentReport
from miva_contracts.operator import BridgeRequest, OnCallPageRequest, OperatorReport
from miva_contracts.retrieval import DocumentSearchRequest, IncidentSearchRequest
from miva_contracts.tickets import TicketDraft, TicketList, TicketQuery

from .adapters.interfaces import (
    CallDesk,
    Handset,
    KnowledgeSearch,
    MeetingRoom,
    MeetingScheduler,
    OperatorDesk,
    Pager,
    PhoneCaller,
    PodControl,
    Ticketing,
    Troubleshooter,
    WebSearch,
)
from .adapters.knowledge import compact_documents, compact_incidents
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
PAGE_TEAM = "page_team"
PHONE_CALL = "phone_call"
CHECK_LOGS_OF_CHANNEL = "check_logs_of_channel"
CREATE_TICKET = "create_ticket"
CALL_ONCALL_SRE = "call_oncall_sre"
CREATE_BRIDGE = "create_bridge"
CHECK_POD_STATUS = "check_pod_status"
RESTART_POD = "restart_pod"
TROUBLESHOOT = "troubleshoot"
REPORT_INCIDENT = "report_incident"
HANDOFF = "handoff"
SEARCH_PAST_INCIDENTS = "search_past_incidents"
SEARCH_DOCUMENTS = "search_documents"
CLOSE_INCIDENT = "close_incident"
RESUME_PLAN = "resume_plan"
REQUEST_RESTART = "request_restart"
REQUEST_CLOSE = "request_close"


@dataclass
class MivaAdapters:
    web: WebSearch | None = None  # None: tool not configured (missing key) -> the tool reports it
    room: MeetingRoom | None = None
    scheduler: MeetingScheduler | None = None
    tickets: Ticketing | None = None
    pager: Pager | None = None
    phone: PhoneCaller | None = None  # the caller agent (or simulated)
    desk: OperatorDesk | None = None  # the backend's operator desk (operator / SRE console tools)
    pods: PodControl | None = None  # the simulated estate's pods
    troubleshooter: Troubleshooter | None = None  # the backend's troubleshooting agent
    knowledge: KnowledgeSearch | None = None  # the backend's knowledge retrieval
    handset: Handset | None = None  # the paired phone on the phone edge (miva-phone-mcp tools)
    call_desk: CallDesk | None = None  # miva-wss: call briefs, owner requests, messages (caller agent tools)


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

    async def ticket_create(**kw) -> dict:
        draft = TicketDraft.model_validate(kw)
        return (await _need(a.tickets, "ticketing").create_ticket(draft)).model_dump(mode="json")

    async def ticket_update(ticket_id: str, comment: str | None = None, status: str | None = None) -> dict:
        t = await _need(a.tickets, "ticketing").update_ticket(ticket_id, comment, status)  # type: ignore[arg-type]
        return t.model_dump(mode="json")

    async def ticket_search(**kw) -> dict:
        found = await _need(a.tickets, "ticketing").search_tickets(TicketQuery.model_validate(kw))
        return TicketList(tickets=found).model_dump(mode="json")

    async def page_team(team: str, person: str, summary: str, incident_id: str) -> dict:
        return await _need(a.pager, "paging").page(team, person, incident_id, summary)

    async def phone_call(**kw) -> dict:
        req = PhoneCallRequest.model_validate(kw)
        return (await _need(a.phone, "the caller agent").call(req)).model_dump(mode="json")

    async def check_logs_of_channel(channel: str, minutes: float = 10, limit: int = 40) -> dict:
        return (await _need(a.desk, "the operator desk").channel_logs(channel, minutes, limit)).model_dump(mode="json")

    async def create_ticket(**kw) -> dict:
        report = OperatorReport.model_validate(kw)
        return (await _need(a.desk, "the operator desk").submit_report(report)).model_dump(mode="json")

    async def call_oncall_sre(**kw) -> dict:
        req = OnCallPageRequest.model_validate(kw)
        return (await _need(a.desk, "the operator desk").page_oncall(req)).model_dump(mode="json")

    async def create_bridge(**kw) -> dict:
        req = BridgeRequest.model_validate(kw)
        return (await _need(a.desk, "the operator desk").open_bridge(req)).model_dump(mode="json")

    async def close_incident(incident: str, requested_by: str, note: str | None = None) -> dict:
        req = MivaCloseRequest(requested_by=requested_by, note=note)
        return (await _need(a.desk, "the operator desk").close_incident(incident, req)).model_dump(mode="json")

    async def resume_plan(incident: str, requested_by: str) -> dict:
        req = ResumePlanRequest(requested_by=requested_by)
        return (await _need(a.desk, "the operator desk").resume_plan(incident, req)).model_dump(mode="json")

    async def request_restart(incident: str, system: str, requested_by: str) -> dict:
        req = RestartRequest(system=system, requested_by=requested_by)  # type: ignore[arg-type]
        return (await _need(a.desk, "the operator desk").request_restart(incident, req)).model_dump(mode="json")

    async def request_close(incident: str, requested_by: str) -> dict:
        req = CloseReviewRequest(requested_by=requested_by)
        return (await _need(a.desk, "the operator desk").request_close(incident, req)).model_dump(mode="json")

    async def check_pod_status(channel: str | None = None, system: str | None = None) -> dict:
        return await _need(a.pods, "the estate (simulator)").pod_status(channel, system)

    async def restart_pod(channel: str, system: str) -> dict:
        return await _need(a.pods, "the estate (simulator)").restart_pod(channel, system)

    async def troubleshoot(text: str, channel: str | None = None) -> dict:
        advice = await _need(a.troubleshooter, "the troubleshooting agent").troubleshoot(text, channel)
        return advice.model_dump(mode="json")

    async def report_incident(**kw) -> dict:
        report = IncidentReport.model_validate(kw)
        return (await _need(a.desk, "the operator desk").report_incident(report)).model_dump(mode="json")

    async def handoff(**kw) -> dict:
        req = HandoffRequest.model_validate(kw)
        return (await _need(a.desk, "the operator desk").handoff(req)).model_dump(mode="json")

    async def search_past_incidents(query: str, caller: str, k: int = 5) -> dict:
        req = IncidentSearchRequest(query=query, k=k, caller=caller)  # type: ignore[arg-type]
        return compact_incidents(await _need(a.knowledge, "knowledge retrieval").search_incidents(req))

    async def search_documents(query: str, caller: str, doc_types: list[str] | None = None, k: int = 5) -> dict:
        req = DocumentSearchRequest(query=query, k=k, doc_types=doc_types or [], caller=caller)  # type: ignore[arg-type]
        return compact_documents(await _need(a.knowledge, "knowledge retrieval").search_documents(req))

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
        PAGE_TEAM: page_team,
        PHONE_CALL: phone_call,
        CHECK_LOGS_OF_CHANNEL: check_logs_of_channel,
        CREATE_TICKET: create_ticket,
        CALL_ONCALL_SRE: call_oncall_sre,
        CREATE_BRIDGE: create_bridge,
        CHECK_POD_STATUS: check_pod_status,
        RESTART_POD: restart_pod,
        TROUBLESHOOT: troubleshoot,
        REPORT_INCIDENT: report_incident,
        HANDOFF: handoff,
        SEARCH_PAST_INCIDENTS: search_past_incidents,
        SEARCH_DOCUMENTS: search_documents,
        CLOSE_INCIDENT: close_incident,
        RESUME_PLAN: resume_plan,
        REQUEST_RESTART: request_restart,
        REQUEST_CLOSE: request_close,
    }.items():
        registry.register(name, fn)
