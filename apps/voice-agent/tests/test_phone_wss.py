"""miva-wss and MIVA's caller agent: the socket handshake, the desk's HTTP routes, the sample agent, and the caller
agent against a fake Gemini Live session in virtual time (no model is called). Numbers are fictional."""

import asyncio
import math
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient
from miva_config import Settings
from miva_contracts.call_audio import (
    CALL_AUDIO_PATH,
    CallAudioEnd,
    CallAudioHello,
    CallBrief,
    OwnerReply,
    parse_control,
)
from miva_contracts.events import CloudEvent
from miva_voice.conversation.tools import ToolCall, ToolSpec
from miva_voice.phone.agents import LevelMeter, SampleCallAgent, dbfs, load_wav
from miva_voice.phone.brains import BrainEvent
from miva_voice.phone.caller import CallerAgent, CallerTools
from miva_voice.phone.incoming import IncomingDesk
from miva_voice.phone.prompting import AUDIBLE, NOTE, OWNER_BUSY, OWNER_LATE, OWNER_TAKES, TALK_OVER
from miva_voice.phone.reporter import MemoryReporter
from miva_voice.phone.server import PhoneDeps, create_app
from miva_voice.phone.session import CallSession
from miva_voice.phone.store import CallMemory, MemoryCallStore, number_key
from miva_voice.testing.fakes import FakeToolbox
from starlette.websockets import WebSocketDisconnect

TOKEN = "test-audio-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ASHA = "+919845000001"


def tone(rate: int, secs: float, amp: float = 0.3) -> bytes:
    t = np.arange(int(rate * secs)) / rate
    return (amp * 32767 * np.sin(2 * math.pi * 440 * t)).astype("<i2").tobytes()


def cfg(**pa) -> Settings:
    return Settings(_env_file=None, phone_audio_token=TOKEN, phone_audio=pa)


def hello(direction="outgoing", **kw) -> CallAudioHello:
    return CallAudioHello(call_id="call1", subject="call/c-0123456789ab", direction=direction, number=ASHA, **kw)


async def fast(_):
    return None


# ----------------------------------------------------------------------------------------------- the socket


def sample_app(c_=None, **deps):
    c_ = c_ or cfg(agent="sample")
    return create_app(c_, PhoneDeps(agent=lambda: SampleCallAgent(c_, sleep=fast), **deps))


def test_no_token_or_wrong_token_is_refused_on_the_socket_and_the_desk():
    with TestClient(sample_app()) as c:
        for headers in ({}, {"Authorization": "Bearer nope"}):
            with pytest.raises(WebSocketDisconnect) as e, c.websocket_connect(CALL_AUDIO_PATH, headers=headers):
                pass
            assert e.value.code == 1008
            assert c.post("/phone/briefs", json={"number": "121", "message": "x"}, headers=headers).status_code == 401
    open_app = create_app(Settings(_env_file=None), PhoneDeps(agent=lambda: SampleCallAgent(cfg())))  # no token set
    with TestClient(open_app) as c, pytest.raises(WebSocketDisconnect):
        with c.websocket_connect(CALL_AUDIO_PATH, headers={"Authorization": "Bearer "}) as ws:
            ws.receive_text()


def test_hello_must_come_first_and_formats_must_match():
    with TestClient(sample_app()) as c:
        with c.websocket_connect(CALL_AUDIO_PATH, headers=AUTH) as ws:
            ws.send_text(CallAudioEnd().model_dump_json())
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
        with c.websocket_connect(CALL_AUDIO_PATH, headers=AUTH) as ws:
            ws.send_text(hello(in_rate=8000).model_dump_json())
            assert isinstance(parse_control(ws.receive_text()), CallAudioEnd)


def test_sample_agent_plays_the_recording_measures_the_caller_and_reports_the_call(tmp_path):
    sample = tmp_path / "sample.wav"
    with wave.open(str(sample), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(tone(16000, 0.2))
    c_ = cfg(agent="sample", sample_file=sample, sample_delay_s=0, sample_repeat=1)
    agents: list[SampleCallAgent] = []
    reporter = MemoryReporter()

    def factory():
        agents.append(SampleCallAgent(c_, sleep=fast))
        return agents[-1]

    with TestClient(create_app(c_, PhoneDeps(agent=factory, reporter=reporter))) as c:
        c.post("/phone/briefs", json={"number": ASHA}, headers=AUTH)  # MIVA dialled it (dial_number's brief)
        with c.websocket_connect(CALL_AUDIO_PATH, headers=AUTH) as ws:
            ws.send_text(hello().model_dump_json())
            assert parse_control(ws.receive_text()).agent == "sample"
            got = b""
            while len(got) < int(24000 * 0.2) * 2:
                got += ws.receive_bytes()
            assert abs(len(got) - 9600) <= 960 and dbfs(got) > -20
            caller = tone(16000, 1.0, 0.1)
            for i in range(0, len(caller), 640):
                ws.send_bytes(caller[i : i + 640])
            ws.send_text(CallAudioEnd().model_dump_json())
    assert agents[0].played == 1 and agents[0].meter.levels[0] > -30
    views = [f.call for f in reporter.frames if f.type == "call"]
    assert views[0].party.endswith("001") and "98450" not in views[0].party, "the console gets the number masked"
    assert views[-1].status == "ended"


def test_the_desk_stores_briefs_and_routes_owner_requests_messages_and_replies_to_the_call():
    store = MemoryCallStore()
    app = sample_app(store=store)
    with TestClient(app) as c:
        r = c.post("/phone/briefs", json={"number": ASHA, "message": "I won't be in today"}, headers=AUTH)
        assert r.json()["ok"] and store.briefs[number_key(ASHA)].message == "I won't be in today"
        assert c.post("/phone/calls/PCA-x/owner-request", json={"session_id": "PCA-x", "reason": "r"},
                      headers=AUTH).status_code == 404  # fmt: skip
        session = CallSession("PCA-1", hello("incoming"), MemoryReporter())
        app.state.calls["PCA-1"] = session
        assert c.post("/phone/calls/PCA-1/owner-request", json={"session_id": "PCA-1", "reason": "Asha wants him"},
                      headers=AUTH).json()["ok"]  # fmt: skip
        assert session.view.status == "waiting_owner" and session.view.owner_request == "Asha wants him"
        c.post("/phone/calls/PCA-1/messages", json={"session_id": "PCA-1", "message": "call back"}, headers=AUTH)
        assert session.view.messages[0].text == "call back"
        c.post("/phone/calls/PCA-1/owner-reply", json={"decision": "busy", "by": "jemuel"}, headers=AUTH)
        assert session.view.owner_reply == "busy" and session.inbox.get_nowait().decision == "busy"


def test_levels_and_wav_resampling(tmp_path):
    assert dbfs(b"\x00\x00" * 100) == -math.inf
    m = LevelMeter(16000)
    m.add(tone(16000, 2.0))
    assert m.summary()["seconds"] == 2 and m.summary()["seconds_with_sound"] == 2
    p = tmp_path / "s.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(8000)
        w.writeframes(np.repeat(np.frombuffer(tone(8000, 1.0), "<i2"), 2).astype("<i2").tobytes())
    assert len(load_wav(p, 24000)) == 24000 * 2


# ----------------------------------------------------------------------------------------------- the caller agent


class FakeLive:
    """A fake voice ("brain"): what MIVA was told to say, the caller audio it got, its events."""

    def __init__(self, name="gemini", manual=False):
        self.name, self.manual = name, manual
        self.texts: list[str] = []
        self._audio: list[bytes] = []
        self.results: list = []
        self.events_q: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def say(self, note):
        self.texts.append(note)

    async def audio(self, pcm):
        self._audio.append(pcm)

    async def tool_results(self, results):
        self.results.append(results)

    async def events(self):
        while (ev := await self.events_q.get()) is not None:
            yield ev

    async def close(self):
        self.closed = True
        self.events_q.put_nowait(None)


class FakeResponder:
    """A fake BrainFactory: hands out the one FakeLive voice."""

    def __init__(self, name="gemini", manual=False):
        self.live = FakeLive(name, manual)
        self.connects: list[dict] = []

    async def connect(self, tools, instructions, prompt=None):
        if self.connects:  # a later voice on the same call (a call cue switched the prompt): a new session
            self.live = FakeLive(self.live.name, self.live.manual)
        self.connects.append({"tools": [t.name for t in tools], "instructions": instructions, "prompt": prompt,
                              "params": {t.name: t.parameters for t in tools}})  # fmt: skip
        return self.live


class FakeSummarizer:
    def __init__(self, text="Asha called about the shift; MIVA said Jemuel is away today."):
        self.text, self.got = text, []

    async def summarize(self, transcript, *, direction, party, purpose):
        self.got.append(transcript)
        return self.text


CALL_PARAMS = {"type": "object", "properties": {"call_id": {"type": "string"}}, "required": ["call_id"]}
SPECS = [
    ToolSpec("end_call", "end", CALL_PARAMS),
    ToolSpec("ask_owner", "ask", {"type": "object"}),
    ToolSpec("take_message", "msg", {"type": "object"}),
    ToolSpec("answer_incoming_call", "a", CALL_PARAMS),
    ToolSpec("press_menu_key", "key", {"type": "object"}),
    ToolSpec("fill_report", "fill", {"type": "object"}),
    ToolSpec("submit_report", "submit", {"type": "object"}),
]


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    async def sleep(self, s):
        self.t += s
        await asyncio.sleep(0)


class Out:
    def __init__(self):
        self.pcm: list[bytes] = []
        self.flushes = 0

    async def send_pcm(self, pcm):
        self.pcm.append(pcm)

    async def flush(self):
        self.flushes += 1


def make_agent(voice="gemini", manual=False, **pa):
    c_ = cfg(agent="live", **pa)
    store, resp, summ, clock = MemoryCallStore(), FakeResponder(voice, manual), FakeSummarizer(), Clock()
    box = FakeToolbox({n.name: {"ok": True, "status": "done"} for n in SPECS}, specs=SPECS)
    agent = CallerAgent(c_, resp, store, summ, lambda _sid: box, clock=clock, sleep=clock.sleep, tick_s=0.25)
    return agent, store, resp, summ, box, clock


async def silent():
    await asyncio.Event().wait()
    yield b""  # pragma: no cover


async def test_an_outgoing_call_says_hello_then_delivers_the_brief_and_is_remembered():
    agent, store, resp, summ, box, clock = make_agent()
    await store.put_brief(CallBrief(number=ASHA, message="tell her I won't be available in shift today",
                                    contact_name="Asha Rao"))  # fmt: skip
    session = CallSession("PCA-1", hello(), MemoryReporter())
    inbound: asyncio.Queue = asyncio.Queue()

    async def caller_audio():
        while (pcm := await inbound.get()) is not None:
            yield pcm

    run = asyncio.create_task(agent.run(session, caller_audio(), Out()))
    for _ in range(20):
        await asyncio.sleep(0)
    c = resp.connects[0]
    assert c["tools"] == ["end_call"], "outgoing: only end_call"
    assert "call_id" not in str(c["params"]["end_call"]), "the call id is never the model's to choose"
    assert "tell her I won't be available in shift today" in c["instructions"] and "Asha Rao" in c["instructions"]
    assert resp.live.texts == [f'{NOTE} The call is connected. Say only: "Hello?" Then stop and wait for them to '
                               'answer.']  # fmt: skip
    assert session.view.purpose.startswith("tell her") and session.view.party == "Asha Rao"
    assert await store.take_brief(ASHA) is None, "a brief is used once"
    inbound.put_nowait(tone(16000, 0.02))
    resp.live.events_q.put_nowait(BrainEvent("input_transcript", text="Hello, Asha here."))
    resp.live.events_q.put_nowait(BrainEvent("transcript", text="Hi Asha, this is MIVA."))
    resp.live.events_q.put_nowait(BrainEvent("tool_call", calls=(ToolCall("t1", "end_call", {}),)))
    await asyncio.wait_for(run, 2)
    await asyncio.gather(*agent._after)
    assert box.calls[0].args == {"call_id": "call1"}, "end_call gets the call id from the transport"
    assert [x.speaker for x in session.transcript.lines] == ["caller", "miva"]
    assert "Caller: Hello, Asha here." in summ.got[0]
    mem = await store.recall(ASHA)
    assert mem[0].summary.startswith("Asha called") and session.view.status == "ended"
    assert session.view.end_reason == "miva ended the call" and resp.live.closed


async def test_an_incoming_call_waits_a_second_then_answers_for_the_owners_desk_with_past_calls_kept_quiet():
    agent, store, resp, _, _, clock = make_agent(owner_name="Jemuel", greet_delay_s=1.0)
    await store.remember(ASHA, CallMemory(at=clock_dt(), direction="incoming", summary="Asha asked about rosters."))
    session = CallSession("PCA-2", hello("incoming", name="Asha Rao"), MemoryReporter())
    run = asyncio.create_task(agent.run(session, silent(), Out()))
    for _ in range(20):
        await asyncio.sleep(0)
    assert clock.t >= 1.0, "it waits greet_delay_s before speaking"
    assert 'Say only: "Hello?"' in resp.live.texts[0] and "desk" not in resp.live.texts[0]
    c = resp.connects[0]
    assert set(c["tools"]) == {"end_call", "ask_owner", "take_message"}, "never answer_incoming_call: that is code"
    assert "PAST CALLS" in c["instructions"] and "do NOT mention them" in c["instructions"]
    assert "Asha asked about rosters." in c["instructions"]
    session.owner_asked("Asha wants Jemuel")
    session.owner_replied(OwnerReply(decision="busy"))
    for _ in range(20):
        await asyncio.sleep(0)
    assert resp.live.texts[-1] == OWNER_BUSY.format(owner="Jemuel")
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)


async def test_take_keeps_miva_holding_the_line_until_the_owner_picks_up_on_the_phone():
    agent, _, resp, _, box, clock = make_agent(owner_name="Jemuel", owner_pickup_s=45, silence_prompt_s=1000)
    session = CallSession("PCA-T", hello("incoming", name="Asha Rao"), MemoryReporter())
    inbound: asyncio.Queue = asyncio.Queue()

    async def caller_audio():
        while (pcm := await inbound.get()) is not None:
            yield pcm

    run = asyncio.create_task(agent.run(session, caller_audio(), Out()))
    await asyncio.sleep(0.01)
    session.owner_asked("Asha wants Jemuel")
    session.owner_replied(OwnerReply(decision="take"))
    for _ in range(30):
        await asyncio.sleep(0)
    took = resp.live.texts[-1]
    assert took == OWNER_TAKES.format(owner="Jemuel") and "do not end the call" in took and "{" not in took
    resp.live.events_q.put_nowait(BrainEvent("tool_call", calls=(ToolCall("t1", "end_call", {}),)))
    for _ in range(30):
        await asyncio.sleep(0)
    assert not run.done(), "MIVA stays on the line while the owner picks up"
    assert not [c for c in box.calls if c.name == "end_call"], "never hung up on the owner"
    inbound.put_nowait(None)  # the owner picked up on the phone: the edge closes the call's audio
    await asyncio.wait_for(run, 2)
    await asyncio.gather(*agent._after)
    assert session.view.end_reason == "taken by Jemuel on the phone"
    assert not [c for c in box.calls if c.name == "end_call"]


async def test_take_not_picked_up_in_time_makes_miva_offer_a_message():
    agent, _, resp, _, box, clock = make_agent(owner_name="Jemuel", owner_pickup_s=45, silence_prompt_s=1000)
    session = CallSession("PCA-L", hello("incoming", name="Asha Rao"), MemoryReporter())
    run = asyncio.create_task(agent.run(session, silent(), Out()))
    await asyncio.sleep(0.01)
    session.owner_asked("Asha wants Jemuel")
    session.owner_replied(OwnerReply(decision="take"))
    for _ in range(400):
        await asyncio.sleep(0)
        if resp.live.texts[-1] == OWNER_LATE.format(owner="Jemuel"):
            break
    assert resp.live.texts[-1] == OWNER_LATE.format(owner="Jemuel")
    assert session.view.status == "talking" and not box.calls
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)


async def test_silence_am_i_audible_twice_then_miva_ends_the_call():
    agent, _, resp, _, box, clock = make_agent(silence_prompt_s=7, silence_recheck_s=3, silence_final_s=10)
    session = CallSession("PCA-3", hello(), MemoryReporter())
    await asyncio.wait_for(agent.run(session, silent(), Out()), 5)
    asked = [t for t in resp.live.texts if t == AUDIBLE]
    assert len(asked) == 2 and box.calls[-1].name == "end_call" and box.calls[-1].args == {"call_id": "call1"}
    assert 2 + 7 + 2 + 3 + 2 + 10 <= clock.t < 40, "7 s quiet, ask; 3 s, ask again; 10 s, end"
    await asyncio.gather(*agent._after)
    assert session.view.end_reason == "no answer"


async def test_the_silence_check_waits_while_the_caller_holds_for_the_owner():
    agent, _, resp, _, box, clock = make_agent(silence_prompt_s=7)
    session = CallSession("PCA-4", hello("incoming"), MemoryReporter())
    run = asyncio.create_task(agent.run(session, silent(), Out()))
    for _ in range(20):
        await asyncio.sleep(0)
    session.owner_asked("Asha wants Jemuel")  # the caller is holding from here on
    for _ in range(2000):
        if clock.t >= 60 or run.done():
            break
        await asyncio.sleep(0)
    assert clock.t >= 60 and not run.done()
    assert AUDIBLE not in resp.live.texts and not box.calls
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)


async def test_caller_tools_never_take_a_tool_outside_the_calls_set():
    box = FakeToolbox({n.name: {"ok": True} for n in SPECS}, specs=SPECS)
    tools = CallerTools(box, "call7", "outgoing")
    assert (await tools.call(ToolCall("x", "ask_owner", {})))["ok"] is False
    await tools.call(ToolCall("x", "end_call", {"call_id": "call999"}))
    assert box.calls[-1].args == {"call_id": "call7"}, "a model-supplied call id is replaced by the transport's"


# ----------------------------------------------------------------------------------------------- incoming desk


def clock_dt():
    from datetime import UTC, datetime

    return datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


def call_ev(kind: str, subject: str = "call/c-aaaaaaaaaaaa", **data) -> CloudEvent:
    return CloudEvent(id=f"e-{kind}-{subject[-4:]}", source="/miva/phone-edge", type=f"com.miva.{kind}.v1",
                      subject=subject, time=clock_dt(), seq=1, data={"line": "call1", **data})  # fmt: skip


async def test_miva_answers_a_ringing_call_but_not_one_that_stopped_or_a_waiting_call():
    calls: list[tuple[str, dict]] = []

    class Box:
        async def call_raw(self, call):
            calls.append((call.name, call.args))
            return {"ok": True}

        async def aclose(self):
            pass

    events = [
        call_ev("call.incoming", number=ASHA),
        call_ev("call.incoming", "call/c-bbbbbbbbbbbb"),
        call_ev("call.missed", "call/c-bbbbbbbbbbbb"),
        call_ev("call.waiting", "call/c-cccccccccccc"),
    ]

    async def feed():
        for e in events:
            yield e
        await asyncio.sleep(0.05)

    async def ring(s):
        await asyncio.sleep(0.01)

    desk = IncomingDesk(feed, lambda _scope: Box(), answer_after_s=1.5, sleep=ring)
    await desk.run()
    assert calls == [("answer_incoming_call", {"call_id": "call1"})]
    assert desk.answered == ["call/c-aaaaaaaaaaaa"]


async def test_a_caller_who_keeps_saying_hello_gets_miva_cutting_in_and_is_held_back_meanwhile():
    agent, _, resp, _, _, clock = make_agent("gemini", False, talk_over_s=6, barge_mute_s=2.5, silence_prompt_s=30)
    session = CallSession("PCA-5", hello(), MemoryReporter())
    hello_frame = tone(16000, 0.02)

    sent_at: list[float] = []

    async def hello_hello():  # the caller never stops talking
        while clock.t < 12:
            await clock.sleep(0.02)
            sent_at.append(clock.t)
            yield hello_frame

    run = asyncio.create_task(agent.run(session, hello_hello(), Out()))
    await asyncio.wait_for(asyncio.shield(run), 5)
    said = resp.live.texts
    assert said[0].endswith('"Hello?" Then stop and wait for them to answer.')
    assert TALK_OVER in said and said.count(TALK_OVER) <= 2, "MIVA cuts in, at most once per talk_over_s"
    muted = [t for t, a in zip(sent_at, resp.live._audio, strict=False) if a == bytes(len(a))]
    assert muted, "the caller is held back while MIVA cuts in"
    assert max(muted) - min(muted) <= 2.5 + 0.3, "only for barge_mute_s"
    assert resp.live._audio[-1] == hello_frame, "and heard again afterwards"


def test_phone_turn_taking_settings_reach_gemini():
    from google.genai import types
    from miva_voice.conversation.responder import realtime_input

    rc = realtime_input(cfg().phone_audio)
    aad = rc.automatic_activity_detection
    assert aad.start_of_speech_sensitivity == types.StartSensitivity.START_SENSITIVITY_LOW
    assert aad.end_of_speech_sensitivity == types.EndSensitivity.END_SENSITIVITY_HIGH
    assert aad.silence_duration_ms == 500 and not aad.disabled
    assert rc.activity_handling == types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS, (
        "a real interruption still stops MIVA"
    )
