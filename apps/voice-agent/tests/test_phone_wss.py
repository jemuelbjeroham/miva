"""miva-wss: the phone edge's call audio socket. Auth and handshake in code, the sample agent, and the live agent
against a fake Gemini Live session (no model is called)."""

import math
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient
from miva_config import Settings
from miva_contracts.call_audio import (
    CALL_AUDIO_PATH,
    CallAudioEnd,
    CallAudioFlush,
    CallAudioHello,
    CallAudioReady,
    parse_control,
)
from miva_voice.conversation.responder import ResponderEvent
from miva_voice.phone.agents import LevelMeter, LiveCallAgent, SampleCallAgent, dbfs, load_wav
from miva_voice.phone.application import agent_factory
from miva_voice.phone.server import create_app
from starlette.websockets import WebSocketDisconnect

TOKEN = "test-audio-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
HELLO = CallAudioHello(call_id="call1", subject="call/c-0123456789ab").model_dump_json()


def tone(rate: int, secs: float, amp: float = 0.3) -> bytes:
    t = np.arange(int(rate * secs)) / rate
    return (amp * 32767 * np.sin(2 * math.pi * 440 * t)).astype("<i2").tobytes()


def cfg(tmp_path=None, **pa) -> Settings:
    return Settings(_env_file=None, phone_audio_token=TOKEN, phone_audio=pa)


async def fast(_):
    return None


# ----------------------------------------------------------------------------------------------- handshake


def test_no_token_wrong_token_or_no_server_token_is_refused():
    app = create_app(cfg(), lambda: SampleCallAgent(cfg()))
    with TestClient(app) as c:
        for headers in ({}, {"Authorization": "Bearer nope"}):
            with pytest.raises(WebSocketDisconnect) as e, c.websocket_connect(CALL_AUDIO_PATH, headers=headers):
                pass
            assert e.value.code == 1008
    open_app = create_app(Settings(_env_file=None), lambda: SampleCallAgent(cfg()))  # no PHONE_AUDIO_TOKEN set
    with TestClient(open_app) as c, pytest.raises(WebSocketDisconnect):
        with c.websocket_connect(CALL_AUDIO_PATH, headers={"Authorization": "Bearer "}) as ws:
            ws.receive_text()


def test_hello_must_come_first_and_formats_must_match():
    app = create_app(cfg(), lambda: SampleCallAgent(cfg()))
    with TestClient(app) as c:
        with c.websocket_connect(CALL_AUDIO_PATH, headers=AUTH) as ws:
            ws.send_text(CallAudioEnd().model_dump_json())
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
        with c.websocket_connect(CALL_AUDIO_PATH, headers=AUTH) as ws:
            ws.send_text(CallAudioHello(call_id="call1", subject="call/c-1", in_rate=8000).model_dump_json())
            assert isinstance(parse_control(ws.receive_text()), CallAudioEnd)


# ----------------------------------------------------------------------------------------------- sample agent


def test_sample_agent_plays_the_recording_and_measures_the_caller(tmp_path):
    sample = tmp_path / "sample.wav"
    with wave.open(str(sample), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(tone(16000, 0.2))
    c_ = cfg(sample_file=sample, sample_delay_s=0, sample_repeat=1)
    agents: list[SampleCallAgent] = []

    def factory():
        agents.append(SampleCallAgent(c_, sleep=fast))
        return agents[-1]

    with TestClient(create_app(c_, factory)) as c, c.websocket_connect(CALL_AUDIO_PATH, headers=AUTH) as ws:
        ws.send_text(HELLO)
        ready = parse_control(ws.receive_text())
        assert isinstance(ready, CallAudioReady) and ready.agent == "sample"
        got = b""
        while len(got) < int(24000 * 0.2) * 2:  # 0.2 s resampled to 24 kHz
            got += ws.receive_bytes()
        assert abs(len(got) - 9600) <= 960 and dbfs(got) > -20
        for i in range(0, len(caller := tone(16000, 1.0, 0.1)), 640):
            ws.send_bytes(caller[i : i + 640])
        ws.send_text(CallAudioEnd().model_dump_json())
    assert agents[0].played == 1
    assert agents[0].meter.levels and agents[0].meter.levels[0] > -30, "the caller's audio reached MIVA"


def test_wav_resampling_and_levels():
    assert dbfs(b"\x00\x00" * 100) == -math.inf
    m = LevelMeter(16000)
    m.add(tone(16000, 2.0))
    assert m.summary()["seconds"] == 2 and m.summary()["seconds_with_sound"] == 2


def test_the_default_agent_is_the_free_sample_one():
    assert agent_factory(Settings(_env_file=None))().name == "sample"


# ----------------------------------------------------------------------------------------------- live agent


class FakeSession:
    def __init__(self):
        self.audio: list[bytes] = []
        self.texts: list[str] = []
        self.closed = False

    async def send_text(self, text, *, respond=False):
        self.texts.append(text)

    async def send_audio(self, pcm):
        self.audio.append(pcm)

    async def events(self):
        yield ResponderEvent("audio", pcm=b"\x05" * 960)
        yield ResponderEvent("interrupted")
        yield ResponderEvent("audio", pcm=b"\x06" * 960)
        import asyncio

        await asyncio.sleep(3600)

    async def close(self):
        self.closed = True


class FakeResponder:
    def __init__(self):
        self.session = FakeSession()
        self.prompts: list[str] = []
        self.tools = None

    async def connect(self, tools=(), *, prompt="voice"):
        self.tools, self.prompts = tools, [*self.prompts, prompt]
        return self.session


def test_live_agent_streams_both_ways_flushes_on_interruption_and_has_no_tools():
    r = FakeResponder()
    c_ = cfg(agent="live")
    with TestClient(create_app(c_, lambda: LiveCallAgent(c_, r))) as c:
        with c.websocket_connect(CALL_AUDIO_PATH, headers=AUTH) as ws:
            ws.send_text(HELLO)
            assert parse_control(ws.receive_text()).agent == "live"
            ws.send_bytes(b"\x01" * 640)
            assert ws.receive_bytes() == b"\x05" * 960
            assert isinstance(parse_control(ws.receive_text()), CallAudioFlush)
            assert ws.receive_bytes() == b"\x06" * 960
            ws.send_text(CallAudioEnd().model_dump_json())
    assert r.prompts == ["phone_call"] and tuple(r.tools) == ()
    assert r.session.audio == [b"\x01" * 640] and r.session.texts == [LiveCallAgent.OPENING]
    assert r.session.closed


def test_healthz_shows_the_agent_and_no_call_data():
    with TestClient(create_app(cfg(), lambda: SampleCallAgent(cfg()))) as c:
        assert c.get("/healthz").json() == {"ok": True, "agent": "sample", "calls": 0}


def test_load_wav_resamples(tmp_path):
    p = tmp_path / "s.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(8000)
        w.writeframes(np.repeat(np.frombuffer(tone(8000, 1.0), "<i2"), 2).astype("<i2").tobytes())
    assert len(load_wav(p, 24000)) == 24000 * 2
