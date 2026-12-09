"""The caller's turn-taking, frame by frame: Silero VAD says speech or not (32 ms chunks), Smart Turn v3 says whether
a pause ends the turn. Pure decision logic: the two models come in behind small Protocols (models.py has the real
ONNX ones), so the timing rules are tested without them.

  speech_start  after min_speech_ms of speech (a click or a cough is not a caller)
  speech_end    after end_silence_ms of silence; segment_ms = the stretch of speech
  turn_end      Smart Turn >= turn_threshold on the last turn_window_s of audio (reason "complete"); or, after a
                turn_hold, hold_max_ms more silence (reason "hold_timeout")
  turn_hold     Smart Turn < turn_threshold: they paused mid-thought; any new speech continues the same turn
Smart Turn hears the current turn only (from its first speech, a little before, up to turn_window_s), as Pipecat
feeds it: not an earlier turn of the call.

Each event has `at_ms`: the position in this call's audio stream, so miva-wss can line them up with its own clock.
"""

from __future__ import annotations

from collections import deque
from typing import Protocol

import numpy as np
from miva_config.config import TurnSettings
from miva_contracts.call_audio import TurnEvent

CHUNK = 512  # Silero's window at 16 kHz (32 ms)
RATE = 16_000
PRE_SPEECH_MS = 200  # a little audio before the first word goes to Smart Turn too


class Vad(Protocol):
    def prob(self, chunk: np.ndarray) -> float: ...  # one 512-sample float32 chunk -> speech probability
    def reset(self) -> None: ...


class TurnModel(Protocol):
    def complete(self, audio: np.ndarray) -> float: ...  # up to 8 s float32 at 16 kHz -> P(turn is complete)


class TurnDetector:
    def __init__(self, vad: Vad, turn: TurnModel, cfg: TurnSettings) -> None:
        self.vad, self.turn, self.cfg = vad, turn, cfg
        self.chunk_ms = CHUNK * 1000 // RATE
        self._pending = np.zeros(0, np.float32)
        self._audio: deque[tuple[int, np.ndarray]] = deque(maxlen=int(cfg.turn_window_s * RATE / CHUNK))
        self._turn_start: int | None = None  # the current turn's first speech (ms), kept across a turn_hold
        self.t_ms = 0
        self.speaking = False
        self._run_ms = 0  # speech run before speech_start
        self._silence_ms = 0  # silence run while speaking
        self._seg_start = 0
        self._hold_since: int | None = None

    def feed(self, pcm: bytes) -> list[TurnEvent]:
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        self._pending = np.concatenate([self._pending, x])
        out: list[TurnEvent] = []
        while len(self._pending) >= CHUNK:
            chunk, self._pending = self._pending[:CHUNK], self._pending[CHUNK:]
            out += self._step(chunk)
        return out

    def _step(self, chunk: np.ndarray) -> list[TurnEvent]:
        p = self.vad.prob(chunk)
        self.t_ms += self.chunk_ms
        self._audio.append((self.t_ms, chunk))
        c = self.cfg
        if not self.speaking:
            if p >= c.vad_threshold:
                self._run_ms += self.chunk_ms
                if self._run_ms >= c.min_speech_ms:
                    self.speaking, self._silence_ms = True, 0
                    self._seg_start = self.t_ms - self._run_ms
                    if self._hold_since is None:  # a new turn (after a hold, the same turn goes on)
                        self._turn_start = self._seg_start
                    self._hold_since = None
                    return [TurnEvent(type="speech_start", at_ms=self._seg_start)]
                return []
            self._run_ms = 0
            if self._hold_since is not None and self.t_ms - self._hold_since >= c.hold_max_ms:
                self._hold_since = self._turn_start = None
                return [TurnEvent(type="turn_end", at_ms=self.t_ms, reason="hold_timeout")]
            return []
        if p < c.vad_neg_threshold:
            self._silence_ms += self.chunk_ms
            if self._silence_ms >= c.end_silence_ms:
                return self._pause()
        else:
            self._silence_ms = 0
        return []

    def _pause(self) -> list[TurnEvent]:
        self.speaking, self._run_ms = False, 0
        end = self.t_ms - self._silence_ms
        events = [TurnEvent(type="speech_end", at_ms=end, segment_ms=end - self._seg_start)]
        since = (self._turn_start if self._turn_start is not None else self._seg_start) - PRE_SPEECH_MS
        audio = np.concatenate([c for t, c in self._audio if t > since] or [np.zeros(CHUNK, np.float32)])
        prob = min(max(float(self.turn.complete(audio)), 0.0), 1.0)
        if prob >= self.cfg.turn_threshold:
            self._turn_start = None
            events.append(TurnEvent(type="turn_end", at_ms=self.t_ms, probability=prob, reason="complete"))
        else:
            self._hold_since = self.t_ms
            events.append(TurnEvent(type="turn_hold", at_ms=self.t_ms, probability=prob))
        return events
