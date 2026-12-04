"""Adapter Protocols. `simulator.py` implements them against the broadcast simulator."""

from typing import Protocol

from miva_contracts import CreatedMeeting, CreateMeetingRequest, MeetActionResult, WebSearchResponse
from miva_contracts.caller import PhoneCallRequest, PhoneCallResult
from miva_contracts.handoff import HandoffRequest, HandoffResult
from miva_contracts.incident import IncidentReport, IncidentReportOutcome, TroubleshootAdvice
from miva_contracts.operator import (
    BridgeRequest,
    BridgeResult,
    ChannelLogs,
    OnCallPageRequest,
    OnCallPageResult,
    OperatorReport,
    ReportOutcome,
)
from miva_contracts.retrieval import (
    DocumentSearchRequest,
    DocumentSearchResult,
    IncidentSearchRequest,
    IncidentSearchResult,
)
from miva_contracts.tickets import Ticket, TicketDraft, TicketQuery, TicketStatus


class PlayoutSystem(Protocol):
    async def get_schedule(self, channel: str) -> dict: ...


class AssetStore(Protocol):
    async def get_asset_status(self, channel: str, program_id: str) -> dict: ...
    async def copy_asset(self, channel: str, program_id: str, from_side: str, to_side: str) -> dict: ...
    async def verify_asset_qc(self, channel: str, program_id: str, side: str) -> dict: ...


class SourceFeeds(Protocol):
    async def get_source_feed_health(self, channel: str) -> dict: ...


class MonitoringProbes(Protocol):
    async def get_probe_health(self, channel: str) -> dict: ...


class Pager(Protocol):
    """Sends a page to one on-call person. Who to page is decided by the backend (policies/oncall.yaml)."""

    async def page(self, team: str, person: str, incident_id: str, summary: str) -> dict: ...


class PhoneCaller(Protocol):
    """Phones people down an on-call ladder (the caller agent). Who is on the ladder is decided by the backend;
    numbers live only in the caller agent's private directory."""

    async def call(self, req: PhoneCallRequest) -> PhoneCallResult: ...


class MeetBridge(Protocol):
    async def create_meet_bridge(self, incident_id: str) -> dict: ...


# ---------------------------------------------------------------- MIVA meeting + web tools
class WebSearch(Protocol):
    async def search(self, query: str, *, max_results: int, with_content: bool) -> WebSearchResponse: ...


class MeetingRoom(Protocol):
    """The live Meet call MIVA is in (implemented by the voice agent, reached over HTTP)."""

    async def send_chat(self, text: str) -> MeetActionResult: ...
    async def share_screen_text(self, mode: str, focus: str | None) -> MeetActionResult: ...
    async def read_chat(self, limit: int) -> MeetActionResult: ...
    async def add_participant(self, email: str) -> MeetActionResult: ...
    async def end_meeting(self) -> MeetActionResult: ...


class MeetingScheduler(Protocol):
    async def create_meeting(self, req: CreateMeetingRequest) -> CreatedMeeting: ...


class Ticketing(Protocol):
    """One ticket system (adapters/ticketing/): simulated store, Jira or ServiceNow."""

    system: str

    async def create_ticket(self, draft: TicketDraft) -> Ticket: ...
    async def update_ticket(self, ticket_id: str, comment: str | None, status: TicketStatus | None) -> Ticket: ...
    async def search_tickets(self, query: TicketQuery) -> list[Ticket]: ...


class PodControl(Protocol):
    """Pods of the (simulated) estate: status and restart."""

    async def pod_status(self, channel: str | None, system: str | None) -> dict: ...
    async def restart_pod(self, channel: str, system: str) -> dict: ...


class Troubleshooter(Protocol):
    """The backend's troubleshooting agent (advice only)."""

    async def troubleshoot(self, text: str, channel: str | None) -> TroubleshootAdvice: ...


class KnowledgeSearch(Protocol):
    """The backend's knowledge retrieval (past incidents, documents). `caller` in each request is set by the MCP
    server from the agent's endpoint; the backend turns it into the access levels the caller may read."""

    async def search_incidents(self, req: IncidentSearchRequest) -> IncidentSearchResult: ...
    async def search_documents(self, req: DocumentSearchRequest) -> DocumentSearchResult: ...


class OperatorDesk(Protocol):
    """The backend's operator desk (/operator/*, /channels/*). The operator tools hand their work to it: severity,
    duplicate checks, routing and on-call rota are the backend's business, decided by code there."""

    async def channel_logs(self, channel: str, minutes: float, limit: int) -> ChannelLogs: ...
    async def submit_report(self, report: OperatorReport) -> ReportOutcome: ...
    async def page_oncall(self, req: OnCallPageRequest) -> OnCallPageResult: ...
    async def open_bridge(self, req: BridgeRequest) -> BridgeResult: ...
    async def report_incident(self, report: IncidentReport) -> IncidentReportOutcome: ...
    async def handoff(self, req: HandoffRequest) -> HandoffResult: ...
