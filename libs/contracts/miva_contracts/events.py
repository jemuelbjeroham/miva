"""MIVA's event catalogue: CloudEvents 1.0 envelopes, their typed data, and where each event goes.

    type   = com.miva.<name>        e.g. com.miva.call.incoming.v1
    source = miva-edge | miva-agent
    subject= call/<call_id> for call events; phone, contacts, history otherwise
    seq    = per subject, increasing (a consumer can spot gaps and order within one call)

Routing: `direct` events also go to the live stream (the edge's GET /events, SSE); every event with a `topic` goes
to that Kafka topic, keyed by call_id (or the subject), as a CloudEvents *structured-mode* record: the value is the
whole event as JSON and the content-type header is application/cloudevents+json (`KafkaRecord`).

Phone numbers in events are personal data: consumers must not log them in clear.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

TYPE_PREFIX = "com.miva."
SOURCE_EDGE = "miva-edge"
SOURCE_AGENT = "miva-agent"
CLOUDEVENTS_CONTENT_TYPE = "application/cloudevents+json"

TOPIC_CALL_EVENTS = "miva.call-events"
TOPIC_TRANSCRIPTS = "miva.transcripts"
TOPIC_AGENT_EVENTS = "miva.agent-events"


class EventSpec(NamedTuple):
    topic: str  # the Kafka topic
    direct: bool  # also on the live stream
    source: str = SOURCE_EDGE
    push: bool = False  # also a push notification (agent.handoff_requested)


_C, _T, _A = TOPIC_CALL_EVENTS, TOPIC_TRANSCRIPTS, TOPIC_AGENT_EVENTS
CATALOGUE: dict[str, EventSpec] = {
    # phone & connection
    "phone.connected.v1": EventSpec(_C, True),
    "phone.disconnected.v1": EventSpec(_C, True),
    "audio.transport_changed.v1": EventSpec(_C, True),
    # call lifecycle
    "call.incoming.v1": EventSpec(_C, True),
    "call.waiting.v1": EventSpec(_C, True),
    "call.dialing.v1": EventSpec(_C, True),
    "call.alerting.v1": EventSpec(_C, True),
    "call.active.v1": EventSpec(_C, True),
    "call.held.v1": EventSpec(_C, True),
    "call.resumed.v1": EventSpec(_C, True),
    "call.ended.v1": EventSpec(_C, True),
    "call.missed.v1": EventSpec(_C, False),
    "call.dtmf_sent.v1": EventSpec(_C, False),
    # command results
    "command.failed.v1": EventSpec(_C, True),
    # data sync
    "contacts.synced.v1": EventSpec(_C, False),
    "history.synced.v1": EventSpec(_C, False),
    # agent (source miva-agent; not emitted by the edge)
    "agent.session_started.v1": EventSpec(_A, False, SOURCE_AGENT),
    "agent.session_ended.v1": EventSpec(_A, False, SOURCE_AGENT),
    "transcript.segment.v1": EventSpec(_T, False, SOURCE_AGENT),
    "agent.tool_invoked.v1": EventSpec(_A, False, SOURCE_AGENT),
    "call.summary_ready.v1": EventSpec(_A, False, SOURCE_AGENT),
    "agent.handoff_requested.v1": EventSpec(_A, False, SOURCE_AGENT, push=True),
}


def event_type(name: str) -> str:
    return TYPE_PREFIX + name


def event_name(type_: str) -> str:
    return type_.removeprefix(TYPE_PREFIX)


class CloudEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    specversion: Literal["1.0"] = "1.0"
    id: str  # UUID
    source: str
    type: str  # com.miva.<name>
    subject: str  # call/<call_id> | phone | contacts | history
    time: datetime  # UTC
    datacontenttype: Literal["application/json"] = "application/json"
    seq: int  # per subject
    data: dict[str, Any] = Field(default_factory=dict)


class KafkaRecord(BaseModel):
    """One record as it would be produced to Kafka (structured mode). The edge's outbox holds these, one per line."""

    topic: str
    key: str  # call_id, or the subject for non-call events
    headers: dict[str, str] = Field(default_factory=lambda: {"content-type": CLOUDEVENTS_CONTENT_TYPE})
    value: CloudEvent
    offset: int  # position in the edge's outbox for this topic (a relay resumes from here)
    timestamp_ms: int


class KafkaRelayStatus(BaseModel):
    """The edge's relay (outbox -> Kafka): GET /events/relay on miva_phone."""

    enabled: bool  # False: no Kafka configured, events stay in the outbox
    connected: bool = False
    bootstrap: str | None = None
    sent: int = 0  # records Kafka acknowledged since the edge started
    positions: dict[str, int] = Field(default_factory=dict)  # topic -> last acknowledged outbox offset
    outbox: dict[str, int] = Field(default_factory=dict)  # topic -> newest outbox offset
    lag: int = 0  # records in the outbox Kafka has not acknowledged yet
    last_error: str | None = None
    last_sent_at: datetime | None = None


# ---- data (edge events) -------------------------------------------------------------------------------------------
Initiator = Literal["miva", "phone"]  # MIVA's API, or someone on the handset
Answerer = Literal["miva", "phone", "remote"]  # remote: the other side picked up an outgoing call


class PhoneConnected(BaseModel):
    phone: str  # masked Bluetooth address
    name: str | None = None
    codec: str | None = None  # CVSD | mSBC | LC3-SWB


class PhoneDisconnected(BaseModel):
    phone: str
    reason: Literal["requested", "link_lost"]


class AudioTransportChanged(BaseModel):
    state: str  # idle | pending | active | error
    codec: str | None = None


class _Call(BaseModel):
    call_id: str  # MIVA's id for this call (unique across calls)
    line: str  # the phone's call object (call1, ...): what the edge's call routes take


class CallIncoming(_Call):
    number: str | None = None
    name: str | None = None
    known_contact: bool = False


class CallWaiting(CallIncoming):
    active_call_id: str | None = None


class CallDialing(_Call):
    number: str | None = None
    initiated_by: Initiator


class CallAlerting(_Call):
    pass


class CallActive(_Call):
    answered_by: Answerer


class CallHeld(_Call):
    pass


class CallResumed(_Call):
    pass


class CallEnded(_Call):
    reason: Literal["hung_up_by_miva", "rejected_by_miva", "ended"]  # ended: the remote side or the handset
    duration_s: float  # connected time (0 if it never connected)
    answered: bool


class CallMissed(_Call):
    number: str | None = None
    name: str | None = None
    ring_duration_s: float


class DtmfSent(_Call):
    digits: str


class CommandFailed(BaseModel):
    command: str  # dial_number | dial_contact | answer_call | hang_up | ...
    call_id: str | None = None
    error: str
    status: int  # the HTTP status the edge answered with


class ContactsSynced(BaseModel):
    count: int


class HistorySynced(BaseModel):
    count: int
    types: list[str]  # missed | dialed | received


DATA_MODELS: dict[str, type[BaseModel]] = {
    "phone.connected.v1": PhoneConnected,
    "phone.disconnected.v1": PhoneDisconnected,
    "audio.transport_changed.v1": AudioTransportChanged,
    "call.incoming.v1": CallIncoming,
    "call.waiting.v1": CallWaiting,
    "call.dialing.v1": CallDialing,
    "call.alerting.v1": CallAlerting,
    "call.active.v1": CallActive,
    "call.held.v1": CallHeld,
    "call.resumed.v1": CallResumed,
    "call.ended.v1": CallEnded,
    "call.missed.v1": CallMissed,
    "call.dtmf_sent.v1": DtmfSent,
    "command.failed.v1": CommandFailed,
    "contacts.synced.v1": ContactsSynced,
    "history.synced.v1": HistorySynced,
}
