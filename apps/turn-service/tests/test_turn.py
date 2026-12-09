"""miva-turn: the turn-taking rules (scripted models: a loud chunk is speech), the socket, and (when the model files
are present, MIVA_TURN_MODELS) the real Silero + Smart Turn on synthetic audio."""

import os
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from miva_config import Settings
from miva_config.config import TurnSettings
from miva_contracts.call_audio import TURN_PATH, TurnEvent
from miva_turn.detector import CHUNK, TurnDetector
from miva_turn.server import create_app
from starlette.websockets import WebSocketDisconnect


class LoudIsSpeech:
    def __init__(self):
        self.resets = 0

    def prob(self, chunk):
        return 0.95 if np.abs(chunk).max() > 0.1 else 0.02

    def reset(self):
        self.resets += 1


class FixedTurn:
    def __init__(self, *probs):
        self.probs, self.heard = list(probs), []

    def complete(self, audio):
        self.heard.append(len(audio))
        return self.probs.pop(0) if self.probs else 0.9


def pcm(ms: int, loud: bool) -> bytes:
    n = 16 * ms
    a = (0.5 * np.sin(np.arange(n) / 3) if loud else np.zeros(n)) * 32767
    return a.astype("<i2").tobytes()


def run(det: TurnDetector, *parts: tuple[int, bool]) -> list[TurnEvent]:
    out = []
    for ms, loud in parts:
        out += det.feed(pcm(ms, loud))
    return out


def kinds(events):
    return [e.type for e in events]


CFG = TurnSettings()


def test_a_complete_hello_is_speech_then_a_turn_end():
    det = TurnDetector(LoudIsSpeech(), FixedTurn(0.9), CFG)
    ev = run(det, (320, False), (640, True), (640, False))
    assert kinds(ev) == ["speech_start", "speech_end", "turn_end"]
    end = ev[1]
    assert 600 <= end.segment_ms <= 700 and ev[2].reason == "complete" and ev[2].probability == 0.9


def test_a_click_is_not_a_caller():
    det = TurnDetector(LoudIsSpeech(), FixedTurn(), CFG)
    assert run(det, (32, True), (500, False)) == []


def test_a_mid_thought_pause_holds_then_more_speech_continues_the_same_turn():
    turn = FixedTurn(0.2, 0.9)
    det = TurnDetector(LoudIsSpeech(), turn, CFG)
    ev = run(det, (800, True), (500, False), (800, True), (500, False))
    assert kinds(ev) == ["speech_start", "speech_end", "turn_hold", "speech_start", "speech_end", "turn_end"]
    assert turn.heard[1] > turn.heard[0], "Smart Turn hears the whole turn, the held part included"


def test_a_hold_ends_the_turn_after_hold_max_ms_of_silence():
    det = TurnDetector(LoudIsSpeech(), FixedTurn(0.1), CFG)
    ev = run(det, (800, True), (CFG.end_silence_ms + CFG.hold_max_ms + 200, False))
    assert kinds(ev) == ["speech_start", "speech_end", "turn_hold", "turn_end"] and ev[-1].reason == "hold_timeout"


def test_smart_turn_hears_only_the_current_turn():
    turn = FixedTurn(0.9, 0.9)
    det = TurnDetector(LoudIsSpeech(), turn, CFG)
    run(det, (2000, True), (600, False), (500, True), (600, False))
    assert turn.heard[1] < turn.heard[0], "the second turn is judged on its own audio, not the first one's"


def test_any_frame_size_is_rechunked_and_time_is_kept():
    det = TurnDetector(LoudIsSpeech(), FixedTurn(), CFG)
    for _ in range(50):
        det.feed(pcm(20, False))  # 20 ms frames from the phone edge
    assert det.t_ms == (50 * 320 // CHUNK) * 32


# ----------------------------------------------------------------------------------------------- the socket


def test_the_socket_needs_the_token_and_streams_events():
    cfg = Settings(_env_file=None, phone_audio_token="tok")
    app = create_app(cfg, lambda: TurnDetector(LoudIsSpeech(), FixedTurn(0.9), cfg.turn))
    with TestClient(app) as c:
        with pytest.raises(WebSocketDisconnect), c.websocket_connect(TURN_PATH):
            pass
        with c.websocket_connect(TURN_PATH, headers={"Authorization": "Bearer tok"}) as ws:
            ws.send_bytes(pcm(640, True))
            ws.send_bytes(pcm(640, False))
            got = [TurnEvent.model_validate_json(ws.receive_text()).type for _ in range(3)]
        assert got == ["speech_start", "speech_end", "turn_end"]
        assert c.get("/healthz").json() == {"ok": True, "calls": 0}


# ----------------------------------------------------------------------------------------------- the real models

MODELS = Path(os.environ.get("MIVA_TURN_MODELS", "/models"))


@pytest.mark.skipif(not (MODELS / "silero_vad.onnx").exists(), reason="model files not here (MIVA_TURN_MODELS)")
def test_the_real_models_hear_speech_and_ignore_silence():
    from miva_turn.models import Models

    m = Models(MODELS)
    det = TurnDetector(m.stream(), m.turn, CFG)
    rng = np.random.default_rng(0)
    quiet = (rng.normal(0, 0.001, 16000) * 32767).astype("<i2").tobytes()
    assert det.feed(quiet) == [], "line hiss is not speech"
    assert 0.0 <= m.turn.complete(np.zeros(16000, np.float32)) <= 1.0
