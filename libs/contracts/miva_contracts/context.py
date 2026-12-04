"""Context engine wire models (POST /context/pack on the backend).

A user-facing agent (the SRE console's MIVA, the operator console's MIVA) asks the backend's context engine for
the live context it needs for one reply: what the person's screen shows (`ContextView`) plus what they just said
(`query`). The engine keeps the live picture ready at all times and inserts only the sections that matter for this
audience, this screen and this message (`ContextPack`); the rest are named in `available` so the agent knows they
exist. Section text is built by code from MIVA's state; summaries inside it are UNTRUSTED (the agent fences them).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

ContextAudience = Literal["sre_console", "operator_console"]
InsertReason = Literal["always", "on_screen", "mentioned", "focus"]


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContextView(_Wire):
    """What the person's console shows right now (pointers only, never grants anything)."""

    widgets: list[Annotated[str, Field(max_length=80)]] = Field(default_factory=list, max_length=40)  # SRE dashboard
    range: Literal["1h", "24h", "7d"] | None = None  # SRE dashboard time range
    incident_id: Annotated[str | None, Field(max_length=64)] = None  # incident the person has open
    source_id: Annotated[str | None, Field(max_length=64)] = None  # operator: the selected source
    channels: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=64)  # in focus


class ContextRequest(_Wire):
    audience: ContextAudience
    view: ContextView = Field(default_factory=ContextView)
    query: Annotated[str | None, Field(max_length=4000)] = None  # the person's message (UNTRUSTED: only matched)


class ContextSection(_Wire):
    name: str  # e.g. "incidents", "approvals", "incident:INC-…", "channel:CH-04"
    reason: InsertReason
    title: str
    text: str  # compact JSON or lines built by code; may quote UNTRUSTED summaries


class ContextPack(_Wire):
    audience: ContextAudience
    live_at: datetime  # when the engine last refreshed its live picture
    sections: list[ContextSection] = Field(default_factory=list)
    available: list[str] = Field(default_factory=list)  # sections this audience may get, not inserted this time
    chars: int = 0
