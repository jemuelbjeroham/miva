"""Call audio wire models: the phone edge's audio client <-> miva-wss."""

import pytest
from miva_contracts.call_audio import (
    CallAudioEnd,
    CallAudioFlush,
    CallAudioHello,
    CallAudioReady,
    frame_bytes,
    parse_control,
)
from pydantic import ValidationError


def test_every_control_frame_round_trips_by_its_type():
    for m in (CallAudioHello(call_id="call1", subject="call/c-0123456789ab"), CallAudioReady(session_id="s1",
              agent="sample"), CallAudioFlush(), CallAudioEnd(reason="call ended")):  # fmt: skip
        assert parse_control(m.model_dump_json()) == m


def test_unknown_or_malformed_frames_are_refused():
    with pytest.raises(ValidationError):
        parse_control('{"type": "dial", "number": "+919845000001"}')
    with pytest.raises(ValidationError):
        parse_control('{"type": "hello", "call_id": "", "subject": "call/x"}')


def test_frame_sizes():
    assert frame_bytes(16_000, 20) == 640 and frame_bytes(24_000, 20) == 960
