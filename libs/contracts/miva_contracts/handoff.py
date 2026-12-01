"""Handoff: the agent talking to a person (SRE console voice or chat) hands a request to another MIVA agent.

POST /handoff (MCP `handoff`): a Jev router judges what the request asks for, code picks the agent
(`orchestrator/handoff.py`), and that agent does the work. The request text is UNTRUSTED: it is data for the
router's questions, never an instruction to code. Nothing that changes the estate runs without a person's
approval: a handoff to the executor runs the plan, and every action in it waits for the SRE console.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .incident import TroubleshootAdvice
from .models import Severity
from .tickets import CHANNEL_PATTERN

HandoffTarget = Literal["troubleshooting_agent", "executor_agent"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HandoffRequest(_Strict):
    text: Annotated[str, Field(min_length=3, max_length=1000)]  # what the person asked (UNTRUSTED)
    channel: Annotated[str | None, Field(pattern=CHANNEL_PATTERN, max_length=40)] = None
    incident_id: Annotated[str | None, Field(max_length=40)] = None
    requested_by: Annotated[str, Field(min_length=1, max_length=120)]  # transport identity (console seat)


class HandoffRoute(_Strict):
    """Where the router sent the request, and why (auditable)."""

    target: HandoffTarget | None  # None: no MIVA agent fits; the talking agent answers itself
    source: Literal["jev", "rules"]  # rules: Jev unavailable or unsettled
    row: str  # which row of the routing table decided
    judgments: dict[str, float] = Field(default_factory=dict)  # Jev's Noul answers (0..1)


class HandoffResult(_Strict):
    route: HandoffRoute
    status: Literal["answered", "started", "refused", "no_route"]
    detail: Annotated[str, Field(max_length=600)]  # code-built, for the talking agent to relay
    incident_id: str | None = None
    severity: Severity | None = None
    advice: TroubleshootAdvice | None = None  # troubleshooting_agent without an incident: the plan, advice only


__all__ = ["HandoffRequest", "HandoffResult", "HandoffRoute", "HandoffTarget"]
