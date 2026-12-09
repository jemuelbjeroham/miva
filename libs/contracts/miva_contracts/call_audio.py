"""Call audio: the phone edge's audio client (miva_phone.audio, on the VM) <-> miva-wss (voice agent, :8070).

One WebSocket per call, opened by the edge when the call goes active (`WS /phone/call-audio`, bearer
PHONE_AUDIO_TOKEN), closed when it ends.

- Text frames: the control models below (JSON, discriminated by `type`). The edge sends `hello` first.
- Binary frames: raw PCM, mono s16le. Edge -> MIVA at `in_rate` (the caller, from the virtual speaker `miva_in`);
  MIVA -> edge at `out_rate` (MIVA's voice, into the virtual mic `miva_out`).

`hello` names the other party (number, contact name) over this authenticated socket: MIVA needs it to remember
past calls and to find the brief of a call it placed. Both sides log the number masked only.

Also here: what the MCP server and the console hand to miva-wss over HTTP (bearer PHONE_AUDIO_TOKEN):
`CallBrief` (why MIVA is calling, before it dials), `OwnerRequest` / `TakenMessage` (the caller agent's tools),
`OwnerReply` (the owner's answer from the SRE console).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, TypeAdapter

CALL_AUDIO_PATH = "/phone/call-audio"


class CallAudioHello(BaseModel):
    """Edge -> MIVA, first frame: which call, and the audio formats both ways."""

    type: Literal["hello"] = "hello"
    call_id: str = Field(min_length=1, max_length=40)  # the phone's call object (call1, ...)
    subject: str = Field(min_length=1, max_length=80)  # the call's events subject (call/c-<12 hex>)
    direction: Literal["outgoing", "incoming"] = "outgoing"
    number: str | None = Field(default=None, max_length=32)  # the other party, as the phone reports it
    name: str | None = Field(default=None, max_length=80)  # their contact name on the phone, if any
    # A test call from the phone simulator (no phone involved): the caller agent never touches the phone tools for it.
    simulated: bool = False
    in_rate: int = Field(default=16_000, ge=8_000, le=48_000)
    out_rate: int = Field(default=24_000, ge=8_000, le=48_000)
    frame_ms: int = Field(default=20, ge=10, le=100)


class CallAudioReady(BaseModel):
    """MIVA -> edge: the call agent is listening."""

    type: Literal["ready"] = "ready"
    session_id: str
    agent: Literal["sample", "live"]


class CallAudioFlush(BaseModel):
    """MIVA -> edge: drop MIVA's voice that is queued but not yet played (the caller talked over MIVA)."""

    type: Literal["flush"] = "flush"


class CallAudioEnd(BaseModel):
    """Either side: the call's audio session is over."""

    type: Literal["end"] = "end"
    reason: str = Field(default="ended", max_length=200)


CallAudioControl = Annotated[
    CallAudioHello | CallAudioReady | CallAudioFlush | CallAudioEnd, Field(discriminator="type")
]
CONTROL = TypeAdapter(CallAudioControl)


def parse_control(text: str) -> CallAudioHello | CallAudioReady | CallAudioFlush | CallAudioEnd:
    return CONTROL.validate_json(text)


def frame_bytes(rate: int, frame_ms: int) -> int:
    """Bytes in one mono s16le frame: 20 ms at 16 kHz = 640."""
    return rate * frame_ms // 1000 * 2


def _now() -> datetime:
    return datetime.now(UTC)


class CallBrief(BaseModel):
    """Why MIVA is calling: stored by the MCP server's dial_number before it dials, taken by miva-wss when that call
    connects (matched by number; one call at a time on the phone)."""

    number: str = Field(min_length=3, max_length=32)  # the dialable form
    message: str = Field(min_length=1, max_length=1000)  # what the owner asked MIVA to say, in their words
    contact_name: str | None = Field(default=None, max_length=80)
    requested_by: str = Field(default="console", max_length=120)  # the console seat (transport, not the model)
    created_at: datetime = Field(default_factory=_now)


class OwnerRequest(BaseModel):
    """Caller agent tool ask_owner: the caller wants the owner; the console is told."""

    session_id: str = Field(min_length=1, max_length=40)
    reason: str = Field(min_length=1, max_length=300)


class TakenMessage(BaseModel):
    """Caller agent tool take_message: a message for the owner."""

    session_id: str = Field(min_length=1, max_length=40)
    message: str = Field(min_length=1, max_length=1000)
    caller_name: str | None = Field(default=None, max_length=80)
    callback: str | None = Field(default=None, max_length=40)  # a number to call back, as the caller said it


class OwnerReply(BaseModel):
    """The owner's answer on the SRE console: take the call on the handset, or busy (MIVA takes a message)."""

    decision: Literal["take", "busy"]
    by: str = Field(default="console", max_length=120)  # the signed-in user (from the session, never a body)


class CallDeskResult(BaseModel):
    """miva-wss's answer to a brief / owner request / message / reply."""

    ok: bool
    detail: str = ""


# ---------------------------------------------------------------------------------------------- turn detection
TURN_PATH = "/turn"


class TurnEvent(BaseModel):
    """miva-turn -> miva-wss, one socket per call (`WS /turn`, bearer PHONE_AUDIO_TOKEN; binary in: the caller,
    16 kHz mono s16le). What the caller is doing, from Silero VAD (speech) and Smart Turn v3 (is the turn over):

    speech_start  the caller started speaking (a barge-in if MIVA is talking)
    speech_end    they paused; `segment_ms` = how long that stretch of speech was
    turn_end      Smart Turn: their turn is complete (`probability`), or they paused past the hold limit
    turn_hold     Smart Turn: they paused mid-thought (`probability` below the threshold): wait for more
    `at_ms`: position in the call's audio stream (ms since the socket opened)."""

    type: Literal["speech_start", "speech_end", "turn_end", "turn_hold"]
    at_ms: int = Field(ge=0)
    segment_ms: int | None = Field(default=None, ge=0)
    probability: float | None = Field(default=None, ge=0, le=1)
    reason: str | None = Field(default=None, max_length=40)  # turn_end: "complete" | "hold_timeout"
