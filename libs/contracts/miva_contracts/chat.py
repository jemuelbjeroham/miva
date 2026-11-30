"""Console chat frames: the UI's text chat socket `WS /chat/{conversation_id}` (apps/ui WsChat <-> voice agent).

Chat is the console's voice agent in text: the same tools, the same ticket form and the same approval cards. So it
reuses the voice frames (`miva_contracts.voice`) and adds two of its own:
- browser -> agent: `message` (what the person typed), `close` (the person closed the conversation);
- agent -> browser: `conversation` (the conversation's header, plus the turns so far when it is opened again).
`new` instead of an id starts a new conversation. The seat comes from the transport, never from a frame.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .conversations import ConversationInfo, ConversationTurn
from .voice import (
    VoiceApprovalDecisionFrame,
    VoiceConfirmFrame,
    VoiceContextFrame,
    VoiceFormEditFrame,
)

NEW_CONVERSATION = "new"
MESSAGE_MAX_CHARS = 4000


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChatMessageFrame(_Wire):
    type: Literal["message"]
    text: Annotated[str, Field(min_length=1, max_length=MESSAGE_MAX_CHARS)]


class ChatCloseFrame(_Wire):
    """The person closed the conversation: finish what is in flight, then compact and describe it."""

    type: Literal["close"]


ChatInboundFrame = Annotated[
    VoiceContextFrame
    | ChatMessageFrame
    | ChatCloseFrame
    | VoiceConfirmFrame
    | VoiceFormEditFrame
    | VoiceApprovalDecisionFrame,
    Field(discriminator="type"),
]
CHAT_INBOUND = TypeAdapter(ChatInboundFrame)


class ChatConversationFrame(_Wire):
    """Sent when the socket opens (with the turns so far) and whenever the header changes."""

    type: Literal["conversation"] = "conversation"
    info: ConversationInfo
    turns: list[ConversationTurn] = Field(default_factory=list)


__all__ = [
    "CHAT_INBOUND",
    "MESSAGE_MAX_CHARS",
    "NEW_CONVERSATION",
    "ChatCloseFrame",
    "ChatConversationFrame",
    "ChatInboundFrame",
    "ChatMessageFrame",
]
