"""Call audio: the phone edge's audio client (miva_phone.audio, on the VM) <-> miva-wss (voice agent, :8070).

One WebSocket per call, opened by the edge when the call goes active (`WS /phone/call-audio`, bearer
PHONE_AUDIO_TOKEN), closed when it ends.

- Text frames: the control models below (JSON, discriminated by `type`). The edge sends `hello` first.
- Binary frames: raw PCM, mono s16le. Edge -> MIVA at `in_rate` (the caller, from the virtual speaker `miva_in`);
  MIVA -> edge at `out_rate` (MIVA's voice, into the virtual mic `miva_out`).

No phone number crosses this socket: the call is named by its id and subject only.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, TypeAdapter

CALL_AUDIO_PATH = "/phone/call-audio"


class CallAudioHello(BaseModel):
    """Edge -> MIVA, first frame: which call, and the audio formats both ways."""

    type: Literal["hello"] = "hello"
    call_id: str = Field(min_length=1, max_length=40)  # the phone's call object (call1, ...)
    subject: str = Field(min_length=1, max_length=80)  # the call's events subject (call/c-<12 hex>)
    direction: Literal["outgoing", "incoming"] = "outgoing"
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
