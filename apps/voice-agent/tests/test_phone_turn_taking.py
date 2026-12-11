"""MIVA's turn-taking on calls: barge-in and impatience on the gemini voice (miva-turn events), the openai voice
bypassing all of it, the start-of-call fallback, what each brain sends to its model, recording and the simulator.
No model or network: fake connections, virtual time."""

import asyncio
import base64
import json
import os
import stat
import wave
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient
from miva_config import Settings
from miva_contracts.call_audio import CallAudioHello, TurnEvent
from miva_voice.conversation.tools import ToolCall, ToolSpec
from miva_voice.phone.brains import (
    BrainEvent,
    BrainFactory,
    GeminiBrain,
    OpenAIBrain,
    openai_session,
    resample,
)
from miva_voice.phone.caller import CallerAgent, CallerTools
from miva_voice.phone.prompting import GOODBYE, TALK_OVER
from miva_voice.phone.recorder import CallRecorder
from miva_voice.phone.reporter import MemoryReporter
from miva_voice.phone.session import CallSession
from miva_voice.phone.sim.app import create_app as sim_app
from miva_voice.phone.sim.app import phone_line
from miva_voice.phone.store import MemoryCallStore
from miva_voice.testing.fakes import FakeToolbox

from .test_phone_wss import SPECS, Clock, FakeResponder, FakeSummarizer, Out, cfg, hello, tone


class HeldClock(Clock):
    """Time moves only when the test moves it (the agent's own ticks do not advance it)."""

    async def sleep(self, s):
        await asyncio.sleep(0)


def agent_with(voice, manual, held=True, **pa):
    c_ = cfg(agent="live", **pa)
    resp, clock = FakeResponder(voice, manual), (HeldClock() if held else Clock())
    box = FakeToolbox({n.name: {"ok": True, "status": "done"} for n in SPECS}, specs=SPECS)
    agent = CallerAgent(c_, resp, MemoryCallStore(), FakeSummarizer(), lambda _s: box, clock=clock,
                        sleep=clock.sleep, tick_s=0.25)  # fmt: skip
    return agent, resp, clock, box


async def settle(n=30):
    for _ in range(n):
        await asyncio.sleep(0)


async def start(agent, h=None):
    session = CallSession("PCA-t", h or hello(), MemoryReporter())
    out, q = Out(), asyncio.Queue()

    async def inbound():
        while (x := await q.get()) is not None:
            yield x

    run = asyncio.create_task(agent.run(session, inbound(), out))
    await settle()
    return session, out, q, run


async def stop(run, q):
    q.put_nowait(None)
    await asyncio.wait_for(run, 3)


# ----------------------------------------------------------------------------------------------- gemini + miva-turn


async def test_a_barge_in_stops_miva_at_once_and_drops_the_rest_of_that_reply():
    agent, resp, clock, _ = agent_with("gemini", True)
    _, out, q, run = await start(agent)
    ev = resp.live.events_q
    ev.put_nowait(BrainEvent("audio", pcm=b"\x01" * 48000))  # 1 s of MIVA talking
    await settle()
    ev.put_nowait(BrainEvent("caller_speech_start"))  # the caller talks over MIVA
    ev.put_nowait(BrainEvent("audio", pcm=b"\x02" * 960))  # the rest of the interrupted reply
    await settle()
    assert out.flushes == 1 and out.pcm == [b"\x01" * 48000], "MIVA stopped; the rest was not played"
    ev.put_nowait(BrainEvent("caller_speech_end", ms=2400))
    ev.put_nowait(BrainEvent("caller_turn_end"))
    ev.put_nowait(BrainEvent("audio", pcm=b"\x03" * 960))  # MIVA's answer to what they said
    await settle()
    assert out.pcm[-1] == b"\x03" * 960, "after their turn, MIVA's next reply plays"
    await stop(run, q)


async def test_end_call_hangs_up_only_after_mivas_goodbye_has_played_out():
    agent, resp, clock, box = agent_with("gemini", True, end_tail_s=1.0, end_quiet_s=1.2)
    session, out, q, run = await start(agent)
    ev = resp.live.events_q
    clock.t = 2.0  # the opening "Hello?" is over
    ev.put_nowait(BrainEvent("audio", pcm=b"\x01" * 96000))  # "Thank you, goodbye!": 2 s at 24 kHz
    ev.put_nowait(BrainEvent("tool_call", calls=(ToolCall("t1", "end_call", {}),)))  # sent while it still plays
    await settle()
    assert not [c for c in box.calls if c.name == "end_call"], "the phone is not hung up mid-goodbye"
    assert resp.live.results == [], "no tool result: it would make the model speak (and end) again"
    ev.put_nowait(BrainEvent("tool_call", calls=(ToolCall("t2", "end_call", {}),)))  # a repeat is ignored
    await settle()
    assert resp.live.results == [] and len(resp.live.texts) == 1, "no second goodbye asked for"
    ev.put_nowait(BrainEvent("caller_speech_start"))  # the caller says "bye" over it
    await settle()
    assert out.flushes == 0, "a caller's bye does not cut MIVA's goodbye off"
    clock.t = 4.5  # goodbye played (until 4.0) but the line's tail (1 s) has not
    await settle()
    assert not [c for c in box.calls if c.name == "end_call"]
    clock.t = 5.2
    await asyncio.wait_for(run, 3)
    await asyncio.gather(*agent._after)
    assert [c.args for c in box.calls if c.name == "end_call"] == [{"call_id": "call1"}]
    assert session.view.end_reason == "miva ended the call"


async def test_a_model_that_ends_before_speaking_still_gets_its_goodbye_out():
    agent, resp, clock, box = agent_with("gemini", True, end_tail_s=1.0, end_quiet_s=1.2)
    _, out, q, run = await start(agent)
    ev = resp.live.events_q
    clock.t = 5.0
    ev.put_nowait(BrainEvent("tool_call", calls=(ToolCall("t1", "end_call", {}),)))
    await settle()
    assert resp.live.texts[-1] == GOODBYE and resp.live.results == [], "no goodbye yet: asked for one, once"
    clock.t = 5.5
    ev.put_nowait(BrainEvent("audio", pcm=b"\x01" * 48000))  # its goodbye: 1 s (MIVA's window then runs to 8.0)
    await settle()
    clock.t = 8.5  # played, but the line's tail runs to 9.0
    await settle()
    assert not [c for c in box.calls if c.name == "end_call"]
    clock.t = 9.2
    await asyncio.wait_for(run, 3)
    assert [c.name for c in box.calls] == ["end_call"]


async def test_two_short_hellos_unanswered_make_miva_cut_in_after_the_grace():
    agent, resp, clock, _ = agent_with("gemini", True, silence_prompt_s=60)
    _, _, q, run = await start(agent)
    ev = resp.live.events_q
    clock.t += 3  # MIVA's "Hello?" is long done
    for _ in range(2):
        ev.put_nowait(BrainEvent("caller_speech_start"))
        ev.put_nowait(BrainEvent("caller_speech_end", ms=420))
        ev.put_nowait(BrainEvent("caller_turn_end"))
        await settle()
        clock.t += 0.6
    assert TALK_OVER not in resp.live.texts, "not before the grace: the model may still answer"
    clock.t += 1.0  # past the grace
    await settle()
    assert resp.live.texts.count(TALK_OVER) == 1
    await stop(run, q)


async def test_a_real_sentence_or_a_model_answer_is_never_impatience():
    agent, resp, clock, _ = agent_with("gemini", True, silence_prompt_s=60)
    _, _, q, run = await start(agent)
    ev = resp.live.events_q
    clock.t += 3
    ev.put_nowait(BrainEvent("caller_speech_end", ms=420))
    ev.put_nowait(BrainEvent("caller_turn_end"))
    ev.put_nowait(BrainEvent("caller_speech_end", ms=3200))  # "Hi, I wanted to talk about tonight's roster"
    ev.put_nowait(BrainEvent("caller_turn_end"))
    await settle()
    clock.t += 0.6
    ev.put_nowait(BrainEvent("caller_speech_end", ms=400))
    ev.put_nowait(BrainEvent("caller_turn_end"))
    ev.put_nowait(BrainEvent("audio", pcm=b"\x01" * 960))  # the model answered by itself
    await settle()
    clock.t += 3.0
    await settle()
    assert TALK_OVER not in resp.live.texts
    await stop(run, q)


# ----------------------------------------------------------------------------------------------- openai


async def test_the_openai_voice_bypasses_miva_turn_taking_entirely():
    agent, resp, clock, _ = agent_with("openai", False, held=False, talk_over_s=3, silence_prompt_s=60)
    _, out, q, run = await start(agent)
    for _ in range(300):  # 6 s of the caller talking non-stop, no answer
        q.put_nowait(tone(16000, 0.02))
        await clock.sleep(0.02)
    await settle()
    assert TALK_OVER not in resp.live.texts, "no talk-over or impatience rule on the openai voice"
    assert all(a != bytes(len(a)) for a in resp.live._audio), "and the caller is never held back"
    resp.live.events_q.put_nowait(BrainEvent("interrupted"))  # its own VAD heard the caller
    await settle()
    assert out.flushes == 1
    await stop(run, q)


async def test_a_simulated_call_never_reaches_the_phone():
    box = FakeToolbox({"end_call": {"ok": True}}, specs=SPECS)
    tools = CallerTools(box, "sim-1", "outgoing", simulated=True)
    res = await tools.call(ToolCall("x", "end_call", {}))
    assert res["ok"] and res["output"]["simulated"] and box.calls == []


# ----------------------------------------------------------------------------------------------- choosing the voice


def factory(voice, fallback, fail=()):
    made = []

    def connector(name):
        async def connect(tools, instructions, prompt=None):
            made.append(name)
            if name in fail:
                raise RuntimeError(f"{name} 429 quota")
            return SimpleNamespace(name=name)

        return connect

    c_ = cfg(voice=voice, voice_fallback=fallback)
    return BrainFactory(c_, {"gemini": connector("gemini"), "openai": connector("openai")}), made


async def test_one_word_picks_the_voice_and_the_fallback_is_tried_only_at_the_start():
    f, made = factory("gemini", "openai")
    assert (await f.connect([], "x")).name == "gemini" and made == ["gemini"]
    f, made = factory("openai", "gemini")
    assert (await f.connect([], "x")).name == "openai"
    f, made = factory("gemini", "openai", fail=("gemini",))
    assert (await f.connect([], "x")).name == "openai" and made == ["gemini", "openai"]
    f, _ = factory("gemini", "none", fail=("gemini",))
    with pytest.raises(RuntimeError, match="no call voice"):
        await f.connect([], "x")


# ----------------------------------------------------------------------------------------------- the brains


class FakeLiveSession:
    def __init__(self):
        self.sent, self.q = [], asyncio.Queue()

    async def send_audio(self, pcm):
        self.sent.append(("audio", len(pcm)))

    async def send_text(self, text, *, respond=False):
        self.sent.append(("text", respond))

    async def activity_start(self):
        self.sent.append(("activity_start",))

    async def activity_end(self):
        self.sent.append(("activity_end",))

    async def events(self):
        while True:
            yield await self.q.get()

    async def send_tool_results(self, r):
        self.sent.append(("tools", len(r)))

    async def close(self):
        self.sent.append(("close",))


class FakeTurn:
    def __init__(self, events):
        self.got, self._events = [], events

    async def send(self, pcm):
        self.got.append(len(pcm))

    async def events(self):
        for e in self._events:
            yield e
        await asyncio.sleep(3600)

    async def close(self):
        pass


async def test_gemini_brain_turns_miva_turn_events_into_activity_signals():
    live = FakeLiveSession()
    turn = FakeTurn(
        [
            TurnEvent(type="speech_start", at_ms=100),
            TurnEvent(type="speech_end", at_ms=500, segment_ms=400),
            TurnEvent(type="turn_end", at_ms=760, probability=0.9, reason="complete"),
        ]
    )
    brain = GeminiBrain(live, turn)
    assert brain.manual
    await brain.audio(b"\x00" * 640)
    assert live.sent[0] == ("audio", 640) and turn.got == [640], "the caller goes to Gemini and to miva-turn"
    got = []
    async for ev in brain.events():
        got.append((ev.kind, ev.ms))
        if len(got) == 3:
            break
    assert got == [("caller_speech_start", 100), ("caller_speech_end", 400), ("caller_turn_end", 760)]
    assert [s for s in live.sent if s[0].startswith("activity")] == [("activity_start",), ("activity_end",)]


async def test_gemini_brain_closes_an_open_caller_turn_before_miva_speaks():
    live = FakeLiveSession()
    brain = GeminiBrain(live, FakeTurn([]))
    brain.activity_open = True
    await brain.say("[MIVA system] cut in")
    assert live.sent == [("activity_end",), ("text", True)]


class FakeConn:
    def __init__(self, events):
        self.sent, self._events = [], events

    async def send(self, msg):
        self.sent.append(msg)

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for e in self._events:
            yield e


async def test_openai_brain_resamples_in_and_translates_its_events():
    out = base64.b64encode(b"\x05\x00" * 240).decode()
    call = SimpleNamespace(type="function_call", call_id="c1", name="end_call", arguments='{"x": 1}')
    events = [SimpleNamespace(type="input_audio_buffer.speech_started"),
              SimpleNamespace(type="response.output_audio.delta", delta=out),
              SimpleNamespace(type="response.output_audio_transcript.delta", delta="Hello"),
              SimpleNamespace(type="conversation.item.input_audio_transcription.delta", delta="Hi"),
              SimpleNamespace(type="response.done", response=SimpleNamespace(output=[call]))]  # fmt: skip
    conn = FakeConn(events)
    brain = OpenAIBrain(conn, SimpleNamespace(), 16000, 24000)
    assert brain.name == "openai" and not brain.manual
    await brain.audio(b"\x00\x00" * 320)  # 20 ms at 16 kHz
    sent = conn.sent[0]
    assert sent["type"] == "input_audio_buffer.append" and len(base64.b64decode(sent["audio"])) == 480 * 2
    got = [e async for e in brain.events()]
    assert [e.kind for e in got] == ["interrupted", "audio", "transcript", "input_transcript", "tool_call",
                                     "turn_complete"]  # fmt: skip
    assert len(got[1].pcm) == 480 and got[2].text == "Hello" and got[3].text == "Hi"
    assert [(c.id, c.name, c.args) for c in got[4].calls] == [("c1", "end_call", {"x": 1})]
    await brain.tool_results([(ToolCall("c1", "end_call", {}), {"ok": True})])
    assert conn.sent[-2]["item"]["type"] == "function_call_output" and conn.sent[-1] == {"type": "response.create"}


def test_openai_session_uses_its_semantic_vad_and_the_configured_model():
    s = openai_session(cfg(openai_eagerness="high"), [ToolSpec("end_call", "End.", {"type": "object"})], "prompt")
    assert s["model"] == "gpt-realtime-2.1" and s["audio"]["input"]["turn_detection"]["type"] == "semantic_vad"
    assert s["audio"]["input"]["turn_detection"]["eagerness"] == "high"
    assert s["audio"]["input"]["format"] == {"type": "audio/pcm", "rate": 24000}
    assert s["tools"][0]["name"] == "end_call" and s["instructions"] == "prompt"


def test_resample_keeps_the_duration():
    assert len(resample(b"\x00\x00" * 320, 16000, 24000)) == 480 * 2
    assert resample(b"ab", 24000, 24000) == b"ab"


# ----------------------------------------------------------------------------------------------- recording + sim


async def test_recordings_line_miva_up_with_the_caller_and_are_owner_only(tmp_path):
    rec = CallRecorder(tmp_path / "rec", "PCA-1", 16000, 24000)
    rec.caller(b"\x01\x00" * 16000)  # 1 s of caller
    rec.miva(b"\x02\x00" * 2400)  # MIVA answers at the 1 s mark
    files = await rec.save()
    assert stat.S_IMODE(os.stat(tmp_path / "rec").st_mode) == 0o700
    assert all(stat.S_IMODE(os.stat(f).st_mode) == 0o600 for f in files)
    with wave.open(str(files[1])) as w:
        assert w.getframerate() == 24000 and w.getnframes() == 24000 + 2400, "silence up to the 1 s mark"


def test_the_simulator_squeezes_the_voice_like_a_phone_line_and_serves_its_page():
    a = tone(16000, 0.1)
    assert len(phone_line(a)) == len(a) and phone_line(a) != a
    with TestClient(sim_app(Settings(_env_file=None, phone_audio_token="t"))) as c:
        assert "MIVA phone simulator" in c.get("/").text
        assert c.get("/healthz").json()["target"] == "http://miva-wss:8080"
    assert json.dumps(CallAudioHello(call_id="sim-1", subject="call/sim-1", simulated=True).model_dump())


def test_a_tone_is_loud_enough_to_count_as_voice():
    assert np.abs(np.frombuffer(tone(16000, 0.02), "<i2")).max() > 1000
