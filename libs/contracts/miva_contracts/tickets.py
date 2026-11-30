"""Ticket contracts: what the MCP ticketing tools take and return, whichever ticket system is behind them
(simulated store, Jira or ServiceNow). Titles and descriptions come from people and models: UNTRUSTED text.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .models import Severity

TicketSystem = Literal["simulated", "jira", "servicenow"]
TicketStatus = Literal["open", "resolved", "closed"]
TicketPriority = Literal["low", "medium", "high", "critical"]
CHANNEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,39}$"

# Severity -> ticket priority. Decided by code, never by a model.
PRIORITY_OF_SEVERITY: dict[Severity, TicketPriority] = {
    Severity.SEV1: "critical",
    Severity.SEV2: "high",
    Severity.SEV3: "medium",
    Severity.SEV4: "low",
}


def _now() -> datetime:
    return datetime.now(UTC)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Ticket(_Strict):
    id: str  # the system's own key: "T-1042" (simulated), "OPS-17" (Jira), "INC0010042" (ServiceNow)
    system: TicketSystem
    title: str
    description: str = ""
    channel: str | None = None
    status: TicketStatus = "open"
    priority: TicketPriority = "medium"
    severity: Severity | None = None
    incident_id: str | None = None
    related: list[str] = Field(default_factory=list)  # other tickets on the same channel, open when this was raised
    url: str | None = None
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    def match_text(self) -> str:
        """What the duplicate matcher compares a new report against: the title, a sentence-length summary of the
        issue (what similarity models score best; long descriptions dilute the score)."""
        return self.title


class TicketDraft(_Strict):
    """ticket_create input. The backend's ticket desk builds it; priority comes from the severity, in code."""

    title: Annotated[str, Field(min_length=1, max_length=200)]
    description: Annotated[str, Field(max_length=4000)] = ""
    channel: Annotated[str | None, Field(pattern=CHANNEL_PATTERN)] = None
    priority: TicketPriority = "medium"
    severity: Severity | None = None
    incident_id: Annotated[str | None, Field(max_length=64)] = None
    related: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=20)


class TicketQuery(_Strict):
    """ticket_search input: open tickets on a channel, optionally narrowed by text."""

    channel: Annotated[str | None, Field(pattern=CHANNEL_PATTERN)] = None
    open_only: bool = True
    text: Annotated[str | None, Field(max_length=400)] = None
    limit: Annotated[int, Field(ge=1, le=50)] = 20


class TicketList(_Strict):
    tickets: list[Ticket] = Field(default_factory=list)


__all__ = [
    "CHANNEL_PATTERN",
    "PRIORITY_OF_SEVERITY",
    "Ticket",
    "TicketDraft",
    "TicketList",
    "TicketPriority",
    "TicketQuery",
    "TicketStatus",
    "TicketSystem",
]
