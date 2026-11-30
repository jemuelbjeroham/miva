"""Console voice frames: the UI's push-to-talk socket `WS /voice/{session}` (apps/ui WsVoice <-> voice agent).

Audio travels as binary frames (PCM16 mono: 16 kHz up, 24 kHz down). Everything else is one of these JSON frames.
The UI mirrors them in `apps/ui/src/contracts.ts`. The seat's identity comes from the transport, never a frame.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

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


InboundFrame = Annotated[
    VoiceContextFrame | VoiceStopFrame | VoiceConfirmFrame | VoiceFormEditFrame, Field(discriminator="type")
]
INBOUND = TypeAdapter(InboundFrame)


# ------------------------------------------------------------------ voice agent -> browser
class VoiceStateFrame(_Wire):
    type: Literal["state"] = "state"
    state: Literal["listening", "thinking", "speaking"]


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


__all__ = [
    "INBOUND",
    "FormField",
    "InboundFrame",
    "TicketFormView",
    "VoiceConfirmFrame",
    "VoiceContextFrame",
    "VoiceFormEditFrame",
    "VoiceFormFrame",
    "VoiceStateFrame",
    "VoiceStopFrame",
    "VoiceTicketFrame",
    "VoiceTranscriptFrame",
]
