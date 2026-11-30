"""Console chat conversations: stored by the backend (`/conversations`), written by the voice agent's chat session,
compacted by the backend's compaction_agent, listed / renamed / deleted by the consoles (apps/ui).

A conversation has an id, belongs to one console (operator or SRE) and keeps:
- its turns, append-only (what was typed, MIVA's replies, which tools ran, MIVA system notes);
- a rolling `summary` the compaction_agent folds older turns into (every `chat.compaction_interval_s`), so the
  chat model gets summary + recent turns instead of everything;
- when closed: a short `description` (and a title unless a person renamed it), shown on the console's
  conversations widget.
Turn text, the summary and the description come from people, tools and a model: UNTRUSTED (render as text; fence
before a model sees them). The seat comes from the transport, never from a body the browser wrote.
The UI mirrors these in `apps/ui/src/contracts.ts`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

ConsoleKind = Literal["operator", "sre"]
TurnRole = Literal["user", "miva", "tool", "note"]  # note: a MIVA system note (code-built), not a person
ConversationStatus = Literal["open", "closed"]
CONVERSATION_ID_PATTERN = r"^CONV-[0-9a-f]{12}$"

ConversationId = Annotated[str, Field(pattern=CONVERSATION_ID_PATTERN)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConversationTurn(_Wire):
    role: TurnRole
    text: Annotated[str, Field(max_length=8000)]
    at: datetime
    tool: Annotated[str | None, Field(max_length=64)] = None  # role "tool": which tool ran (text = its status)


class ConversationInfo(_Wire):
    """What a console lists. No turns, no summary."""

    conversation_id: ConversationId
    console: ConsoleKind
    seat: str
    title: str
    title_by_user: bool = False  # renamed by a person: the compaction agent never retitles it
    status: ConversationStatus = "open"
    description: str | None = None  # short "what this chat was about", written when it closes
    turns: int = 0
    compacted_through: int = 0  # turns[:compacted_through] are folded into the summary
    compactions: int = 0
    created_at: datetime
    updated_at: datetime
    compacted_at: datetime | None = None
    closed_at: datetime | None = None


class NewConversation(_Wire):
    """Voice agent -> backend when a chat starts. `seat` is the transport identity the voice agent was given."""

    console: ConsoleKind
    seat: Annotated[str, Field(min_length=1, max_length=80)]
    title: Title | None = None


class ConversationTurns(_Wire):
    turns: list[ConversationTurn] = Field(min_length=1, max_length=50)


class ConversationContext(_Wire):
    """What the chat model is given: the compacted summary plus the turns after it (UNTRUSTED text)."""

    info: ConversationInfo
    summary: str | None = None
    turns: list[ConversationTurn] = Field(default_factory=list)


class ConversationDetail(_Wire):
    """A conversation opened again: its header and the latest turns to show."""

    info: ConversationInfo
    turns: list[ConversationTurn] = Field(default_factory=list)


class RenameConversation(_Wire):
    title: Title


__all__ = [
    "CONVERSATION_ID_PATTERN",
    "ConsoleKind",
    "ConversationContext",
    "ConversationDetail",
    "ConversationId",
    "ConversationInfo",
    "ConversationStatus",
    "ConversationTurn",
    "ConversationTurns",
    "NewConversation",
    "RenameConversation",
    "TurnRole",
]
