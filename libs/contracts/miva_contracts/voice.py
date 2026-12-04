"""Console voice frames: the UI's push-to-talk socket `WS /voice/{session}` (apps/ui WsVoice <-> voice agent).

Audio travels as binary frames (PCM16 mono: 16 kHz up, 24 kHz down). Everything else is one of these JSON frames.
The UI mirrors them in `apps/ui/src/contracts.ts`. The seat's identity comes from the transport, never a frame.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .models import PendingAction
from .operator import ConsoleAlarm, ReportOutcome

FormField = Literal["channel", "side", "symptom", "started", "on_air", "viewer_impact", "tried", "programme"]


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------------ browser -> voice agent
class VoiceContextFrame(_Wire):
    """What the person is looking at. Pointers plus the alarms on their screen (UNTRUSTED). Never grants anything."""

    type: Literal["context"]
    console: Literal["sre", "operator"]
    source_id: Annotated[str | None, Field(max_length=64)] = None
    incident_id: Annotated[str | None, Field(max_length=64)] = None
    channels: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=64)  # on the wall
    widgets: list[Annotated[str, Field(max_length=80)]] = Field(default_factory=list, max_length=40)  # SRE dashboard
    range: Literal["1h", "24h", "7d"] | None = None  # SRE dashboard time range
    alarms: list[ConsoleAlarm] = Field(default_factory=list, max_length=20)


class VoiceStopFrame(_Wire):
    type: Literal["stop"]  # mic released: end of the operator's turn


class VoiceConfirmFrame(_Wire):
    """The operator tapped Send (accept) or Cancel on the form card."""

    type: Literal["confirm"]
    accept: bool


class VoiceFormEditFrame(_Wire):
    """The operator corrected a field by typing on the form card."""

    type: Literal["form_edit"]
    field: FormField
    value: Annotated[str, Field(max_length=500)]


class VoiceApprovalDecisionFrame(_Wire):
    """Approve / Reject on the console's approval card. Only this counts as approval (never speech)."""

    type: Literal["approval_decision"]
    token: Annotated[str, Field(min_length=1, max_length=64)]
    approved: bool


InboundFrame = Annotated[
    VoiceContextFrame | VoiceStopFrame | VoiceConfirmFrame | VoiceFormEditFrame | VoiceApprovalDecisionFrame,
    Field(discriminator="type"),
]
INBOUND = TypeAdapter(InboundFrame)


# ------------------------------------------------------------------ voice agent -> browser
class VoiceStateFrame(_Wire):
    type: Literal["state"] = "state"
    state: Literal["listening", "thinking", "speaking"]


class VoiceInterruptedFrame(_Wire):
    """The person spoke over MIVA: drop the audio still queued for playback (barge-in)."""

    type: Literal["interrupted"] = "interrupted"


class VoiceTranscriptFrame(_Wire):
    type: Literal["transcript"] = "transcript"
    role: Literal["user", "miva"]
    text: str
    final: bool = True


class TicketFormView(_Wire):
    """The form as the card shows it. Values are display strings; `missing` lists required fields still empty."""

    status: Literal["filling", "confirming", "sending", "sent", "cancelled", "failed"]
    values: dict[FormField, str] = Field(default_factory=dict)
    missing: list[FormField] = Field(default_factory=list)
    readback: str | None = None  # what MIVA reads back before sending (status confirming)
    error: str | None = None


class VoiceFormFrame(_Wire):
    type: Literal["form"] = "form"
    form: TicketFormView


class VoiceTicketFrame(_Wire):
    type: Literal["ticket"] = "ticket"
    outcome: ReportOutcome


class VoiceApprovalFrame(_Wire):
    """An action MIVA asked for is waiting for approval: the console shows the approval card."""

    type: Literal["approval"] = "approval"
    approval: PendingAction


class VoiceApprovalResultFrame(_Wire):
    """What happened to an approval card: approved and run, rejected, expired or failed."""

    type: Literal["approval_result"] = "approval_result"
    token: str
    status: Literal["done", "failed", "rejected", "expired"]
    tool: str
    detail: str = ""


__all__ = [
    "VoiceApprovalDecisionFrame",
    "VoiceApprovalFrame",
    "VoiceApprovalResultFrame",
    "INBOUND",
    "FormField",
    "InboundFrame",
    "TicketFormView",
    "VoiceConfirmFrame",
    "VoiceContextFrame",
    "VoiceFormEditFrame",
    "VoiceFormFrame",
    "VoiceInterruptedFrame",
    "VoiceStateFrame",
    "VoiceStopFrame",
    "VoiceTicketFrame",
    "VoiceTranscriptFrame",
]
