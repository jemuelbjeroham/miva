"""Call cues (a known recording heard on a call -> one key pressed, then another voice), the DTMF tone helpers, the
switchable voice and the listen-only call tap. Synthetic audio stands in for the real cue (which is local, never in
the repo); a test on the real one runs only where it exists. No model, no network."""

import asyncio
import wave
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from miva_contracts.call_audio import (
    CALL_AUDIO_PATH,
    LIVE_CALLS_PATH,
    TAP_CALLER,
    TAP_MIVA,
    CallAudioEnd,
    TapHello,
    listen_path,
    parse_control,
)
from miva_voice.conversation.tools import ToolCall
from miva_voice.phone import dtmf
from miva_voice.phone.agents import SampleCallAgent
from miva_voice.phone.brains import BrainEvent, SwitchableBrain
from miva_voice.phone.cues import CueBook, CueDetector, CueRule, CueTemplate, load_rules, read_wav
from miva_voice.phone.reporter import MemoryReporter
from miva_voice.phone.server import PhoneDeps, create_app
from miva_voice.phone.sim.app import create_app as sim_app
from miva_voice.phone.sim.app import phone_line
from starlette.websockets import WebSocketDisconnect

from .test_phone_turn_taking import agent_with, settle, start, stop
from .test_phone_wss import AUTH, FakeLive, cfg, hello, tone

RATE = 16_000
ROOT = Path(__file__).resolve().parents[3]
_LOCAL = load_rules(ROOT / "policies" / "call_cues.local.yaml")  # local only: the real cues are never in the repo
REAL_CUE = ROOT / ".miva" / "phone-audio" / "cues" / _LOCAL[0].audio if _LOCAL else ROOT / "no-local-cue"


def speechlike(seed: int, secs: float = 2.5) -> np.ndarray:
    """Voiced 'syllables' with random pitch and two formants: speech-shaped, different for every seed."""
    rng = np.random.default_rng(seed)
    parts = []
    for _ in range(int(secs / 0.12)):
        f0, f1, f2 = rng.uniform(100, 250), rng.uniform(300, 900), rng.uniform(900, 2500)
        t = np.arange(int(0.12 * RATE)) / RATE
        ks = np.arange(1, int(3400 / f0))
        amps = np.exp(-(((ks * f0 - f1) / 150) ** 2)) + np.exp(-(((ks * f0 - f2) / 250) ** 2))
        parts.append((amps[:, None] * np.sin(2 * np.pi * np.outer(ks * f0, t))).sum(0) * np.hanning(len(t)))
    x = np.concatenate(parts)
    return (0.3 * x / np.max(np.abs(x))).astype(np.float32)


def pcm(x: np.ndarray) -> bytes:
    return (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()


def on_a_line(x: np.ndarray, snr_db: float = 25, seed: int = 0) -> np.ndarray:
    y = np.frombuffer(phone_line(pcm(x)), dtype="<i2").astype(np.float32) / 32768
    rng = np.random.default_rng(seed)
    return y + rng.normal(0, np.sqrt(np.mean(y**2)) / 10 ** (snr_db / 20), len(y)).astype(np.float32)


RULE = CueRule(id="test_menu", audio="test_menu.wav", key="1", prompt="test_desk.local", match_s=1.5)
CUE = speechlike(1)


def feed(det: CueDetector, x: np.ndarray, frame: int = 640) -> list[tuple[float, str]]:
    fired, b = [], pcm(x)
    for i in range(0, len(b), frame):
        fired += [((i + frame) / 2 / RATE, r.id) for r in det.feed(b[i : i + frame])]
    return fired


# ----------------------------------------------------------------------------------------------- hearing a cue


def test_a_cue_is_heard_on_a_noisy_phone_line_mid_call_and_fires_once_soon_after_it_starts():
    det = CueDetector([CueTemplate(RULE, CUE)])
    call = np.concatenate([speechlike(7, 3.0), on_a_line(CUE), speechlike(8, 2.0), on_a_line(CUE)])
    fired = feed(det, call)
    assert [r for _, r in fired] == ["test_menu"], "fires once per call, even if the cue plays again"
    assert 3.0 + 1.4 <= fired[0][0] <= 3.0 + 2.2, "as soon as match_s of it is heard, not at its end"


def test_other_speech_never_fires_a_cue():
    det = CueDetector([CueTemplate(RULE, CUE)])
    assert feed(det, np.concatenate([on_a_line(speechlike(s, 3.0)) for s in range(2, 8)])) == []
    assert det.best["test_menu"] < RULE.threshold


def test_a_rule_is_strict_one_key_and_a_missing_recording_or_prompt_skips_it(tmp_path):
    with pytest.raises(ValueError):
        CueRule(id="x", audio="x.wav", key="12")  # one key only: never a PIN or a sequence
    with pytest.raises(ValueError):
        CueRule(id="x", audio="x.wav", key="A")
    with wave.open(str(tmp_path / "ok.wav"), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE)
        w.writeframes(pcm(CUE))
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "desk.local.md").write_text("You are a test desk.")
    rules = tmp_path / "cues.yaml"
    rules.write_text(
        "cues:\n"
        "  - {id: good, audio: ok.wav, key: '1', prompt: desk.local, directions: [outgoing]}\n"
        "  - {id: no_audio, audio: gone.wav, key: '2'}\n"
        "  - {id: no_prompt, audio: ok.wav, key: '3', prompt: missing.local}\n"
    )
    book = CueBook.load(rules, tmp_path, tmp_path / "prompts")
    assert [t.rule.id for t in book.templates] == ["good"]
    assert book.detector("incoming").templates == [] and len(book.detector("outgoing").templates) == 1
    assert load_rules(tmp_path / "none.yaml") == [] and CueBook.load(tmp_path / "none.yaml", tmp_path).templates == []


@pytest.mark.skipif(not REAL_CUE.exists(), reason="the real cue recording is local only (.miva)")
def test_the_real_cue_is_heard_through_a_phone_line():
    det = CueDetector([CueTemplate(CueRule(id="real", audio="x", key="1"), read_wav(REAL_CUE))])
    fired = feed(det, np.concatenate([np.zeros(RATE, np.float32), on_a_line(read_wav(REAL_CUE), 20)]))
    assert len(fired) == 1 and fired[0][0] < 1.0 + 2.5


# ----------------------------------------------------------------------------------------------- DTMF


def test_every_key_tone_is_heard_and_voices_or_noise_are_not():
    for key in "0123456789*#":
        assert dtmf.ToneDetector(24000).feed(dtmf.tone(key, 24000)) == [key]
    det = dtmf.ToneDetector(24000)
    voice = np.interp(np.linspace(0, len(CUE) - 1, int(len(CUE) * 1.5)), np.arange(len(CUE)), CUE)
    assert det.feed(pcm(voice)) == [] and det.feed(tone(24000, 1.0)) == []
    assert dtmf.ToneDetector(24000).feed(dtmf.tone("1", 24000) * 2) == ["1", "1"], "two presses, two keys"


# ----------------------------------------------------------------------------------------------- on a call


def caller_with_cue(simulated: bool):
    agent, resp, clock, box = agent_with("gemini", True, silence_prompt_s=1000)
    box.results["press_menu_key"] = {"ok": True, "status": "done"}
    agent.cues = CueBook([CueTemplate(RULE, CUE)])
    return agent, resp, clock, box, hello("outgoing", simulated=simulated)


async def play(q: asyncio.Queue, x: np.ndarray) -> None:
    b = pcm(x)
    for i in range(0, len(b), 640):
        q.put_nowait(b[i : i + 640])
        if i % 6400 == 0:
            await settle(5)
    await settle(60)


async def test_on_a_simulated_call_the_cue_presses_its_key_as_a_tone_and_the_cues_voice_takes_over():
    agent, resp, clock, box, h = caller_with_cue(simulated=True)
    session, out, q, run = await start(agent, h)
    first = resp.live
    await play(q, np.concatenate([on_a_line(CUE), np.zeros(RATE // 2, np.float32)]))
    for _ in range(50):
        if len(resp.connects) == 2 and resp.live.texts:
            break
        await settle(10)
    assert out.flushes >= 1, "MIVA's voice stops when the cue is heard"
    assert dtmf.ToneDetector(24000).feed(b"".join(out.pcm)) == ["1"], "the far end hears the key's tone"
    assert not [c for c in box.calls if c.name == "press_menu_key"], "a simulated call never reaches the phone"
    assert resp.connects[1]["prompt"] == "test_desk.local" and first.closed, "a new voice on the cue's prompt"
    assert set(resp.connects[1]["tools"]) == {"end_call", "take_message"}, "never the key: that is code"
    assert "press_menu_key" not in resp.connects[0]["tools"]
    assert resp.live.texts[0].endswith('Say only: "Hello?" Then stop and wait for them to answer.')
    assert any("(pressed a menu key)" in x.text for x in session.transcript.lines)
    resp.live.events_q.put_nowait(BrainEvent("audio", pcm=b"\x05" * 960))
    await settle()
    assert out.pcm[-1] == b"\x05" * 960, "the new voice is heard"
    await stop(run, q)


async def test_on_a_real_call_the_cue_presses_its_key_through_the_phone_once():
    agent, resp, clock, box, h = caller_with_cue(simulated=False)
    _, out, q, run = await start(agent, h)
    await play(q, np.concatenate([on_a_line(CUE), on_a_line(CUE)]))
    for _ in range(50):
        if [c for c in box.calls if c.name == "press_menu_key"]:
            break
        await settle(10)
    assert [c.args for c in box.calls if c.name == "press_menu_key"] == [{"key": "1"}]
    assert dtmf.ToneDetector(24000).feed(b"".join(out.pcm)) == [], "the phone presses the key, not MIVA's voice"
    await stop(run, q)


async def test_the_switchable_voice_carries_on_with_the_new_voice_and_drops_the_old_ones_words():
    old, new = FakeLive(), FakeLive()
    sb, got = SwitchableBrain(old), []

    async def collect():
        async for ev in sb.events():
            got.append(ev.pcm)

    task = asyncio.create_task(collect())
    old.events_q.put_nowait(BrainEvent("audio", pcm=b"old"))
    await settle()
    await sb.switch(new)
    old.events_q.put_nowait(BrainEvent("audio", pcm=b"late"))
    new.events_q.put_nowait(BrainEvent("audio", pcm=b"new"))
    await sb.say("hi")
    await sb.tool_results([(ToolCall("t", "end_call", {}), {"ok": True})])
    await settle()
    assert got == [b"old", b"new"] and old.closed and new.texts == ["hi"] and new.results
    await sb.close()
    await asyncio.wait_for(task, 1)


# ----------------------------------------------------------------------------------------------- listening in


def test_a_tap_hears_both_sides_of_a_live_call_and_never_takes_audio_in(tmp_path):
    sample = tmp_path / "sample.wav"
    with wave.open(str(sample), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(24000)
        w.writeframes(tone(24000, 0.3))
    c_ = cfg(agent="sample", sample_file=sample, sample_delay_s=0.3, sample_repeat=1)
    agents: list[SampleCallAgent] = []

    def factory():
        agents.append(SampleCallAgent(c_))
        return agents[-1]

    with TestClient(create_app(c_, PhoneDeps(agent=factory, reporter=MemoryReporter()))) as c:
        assert c.get(LIVE_CALLS_PATH).status_code == 401
        with c.websocket_connect(CALL_AUDIO_PATH, headers=AUTH) as call:
            call.send_text(hello("incoming", simulated=True).model_dump_json())
            parse_control(call.receive_text())
            live = c.get(LIVE_CALLS_PATH, headers=AUTH).json()["calls"]
            assert len(live) == 1 and live[0]["simulated"] and "98450" not in live[0]["party"]
            sid = live[0]["session_id"]
            with pytest.raises(WebSocketDisconnect):
                with c.websocket_connect(listen_path(sid)) as bad:  # no token: refused
                    bad.receive_text()
            with c.websocket_connect(listen_path(sid), headers=AUTH) as tap:
                th = TapHello.model_validate_json(tap.receive_text())
                assert (th.in_rate, th.out_rate) == (16000, 24000)
                tap.send_bytes(b"\x00" * 640)  # ignored: listen only
                call.send_bytes(tone(16000, 0.02))
                sides = set()
                while sides != {TAP_CALLER, TAP_MIVA}:
                    m = tap.receive()
                    if m.get("bytes"):
                        sides.add(m["bytes"][0])
                call.send_text(CallAudioEnd().model_dump_json())
                while (m := tap.receive()).get("text") is None or '"end"' not in m["text"]:
                    pass


def test_the_simulator_lists_its_cue_recordings(tmp_path):
    (tmp_path / "menu.wav").write_bytes(b"RIFF")
    (tmp_path / "notes.txt").write_text("x")
    c_ = cfg(cues_dir=tmp_path)
    with TestClient(sim_app(c_)) as c:
        assert c.get("/cues").json() == {"cues": ["menu.wav"]}
        page = c.get("/").text
        assert "Play cue" in page and "Tap agent's call" in page
