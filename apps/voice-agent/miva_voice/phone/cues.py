"""Call cues: a known recording (an IVR's prompt) heard in the caller's audio -> a fixed reaction, chosen in code.

The rules are local and gitignored (`phone_audio.cues_file`, template policies/call_cues.example.yaml); the
recordings live in `phone_audio.cues_dir` (.miva, never committed). A rule says which recording to listen for, which
key to press when it is heard and, optionally, which (local) prompt MIVA's voice switches to afterwards.

How a cue is heard (no model, no transcription: latency): the reference recording becomes a template of log-mel
frames (telephone band, 20 ms hop) from its first speech, `match_s` long. Every 20 ms of the caller's audio is
compared with it (cosine of the frames with each frame's and each band's mean removed: the spectrum's shape, so
loudness and a steady line colour do not matter); a score of `threshold` or more is a match. Calibrated on the real
cue through a phone line (0.86 clean, 0.71 at 15 dB SNR) against ~40 recorded calls, both voices (at most 0.49).
A cue fires once per call.

The caller's audio can only make a cue fire; what happens then (the key, the prompt) is the rule's, never the audio's.
"""

from __future__ import annotations

import logging
import wave
from collections import deque
from pathlib import Path
from typing import Literal

import numpy as np
import yaml
from pydantic import BaseModel, Field

from .forms import FormSpec

log = logging.getLogger(__name__)
RATE = 16_000
N_FFT, HOP = 512, 320  # 32 ms window, 20 ms hop
F_LO, F_HI, N_MEL = 250.0, 3500.0, 32


class CueRule(BaseModel):
    id: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")
    audio: str  # file in phone_audio.cues_dir (16 kHz mono WAV)
    key: str = Field(pattern=r"^[0-9*#]$")  # the one key pressed when the cue is heard
    prompt: str | None = None  # the voice prompt to switch to afterwards (prompts/<prompt>.md), None = keep MIVA
    opening: str | None = None  # what the new voice says first ("Hello?"), told to it by code
    directions: list[Literal["incoming", "outgoing"]] = ["incoming", "outgoing"]
    start_s: float | None = None  # where the template starts in the recording (None: its first speech)
    match_s: float = Field(default=1.5, ge=0.6, le=4.0)  # how much of the cue must be heard before it fires
    threshold: float = Field(default=0.62, gt=0, lt=1)
    form: FormSpec | None = None  # a form the new voice fills on the call (forms.py), defined only in the local rule


class CueFile(BaseModel):
    cues: list[CueRule] = []


def load_rules(path: Path) -> list[CueRule]:
    if not path.exists():
        return []
    return CueFile.model_validate(yaml.safe_load(path.read_text()) or {}).cues


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, RATE):
            raise ValueError(f"{path.name}: needs 16 kHz mono 16-bit WAV")
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768


def _mel_bank() -> np.ndarray:
    def mel(f):
        return 2595 * np.log10(1 + f / 700)

    def hz(m):
        return 700 * (10 ** (m / 2595) - 1)

    edges = hz(np.linspace(mel(F_LO), mel(F_HI), N_MEL + 2))
    bins = np.fft.rfftfreq(N_FFT, 1 / RATE)
    bank = np.zeros((N_MEL, len(bins)), dtype=np.float32)
    for i in range(N_MEL):
        lo, mid, hi = edges[i], edges[i + 1], edges[i + 2]
        bank[i] = np.clip(np.minimum((bins - lo) / (mid - lo), (hi - bins) / (hi - mid)), 0, None)
    return bank


_BANK = _mel_bank()
_WINDOW = np.hanning(N_FFT).astype(np.float32)


def frames(x: np.ndarray) -> np.ndarray:
    """Log-mel frames (n, N_MEL) of 16 kHz audio, one per HOP."""
    if len(x) < N_FFT:
        return np.zeros((0, N_MEL), dtype=np.float32)
    n = 1 + (len(x) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n)[:, None]
    spec = np.abs(np.fft.rfft(x[idx] * _WINDOW, axis=1)) ** 2
    return np.log(spec @ _BANK.T + 1e-8).astype(np.float32)


def _norm(m: np.ndarray) -> np.ndarray:
    m = m - m.mean(axis=1, keepdims=True)  # per frame: the spectrum's shape, not its loudness
    m = m - m.mean(axis=0, keepdims=True)  # per band: a steady line colour drops out
    return m / (np.linalg.norm(m) + 1e-9)


class CueTemplate:
    def __init__(self, rule: CueRule, audio: np.ndarray) -> None:
        self.rule = rule
        start = rule.start_s
        if start is None:  # its first speech: 50 ms windows above -45 dBFS
            w = RATE // 20
            levels = [20 * np.log10(np.sqrt(np.mean(audio[i : i + w] ** 2)) + 1e-9) for i in range(0, len(audio), w)]
            start = next((i * 0.05 for i, db in enumerate(levels) if db > -45), 0.0)
        a = audio[int(start * RATE) : int((start + rule.match_s) * RATE) + N_FFT]
        self.start_s = start
        self.t = _norm(frames(a))
        self.n = len(self.t)
        if self.n < 20:
            raise ValueError(f"cue {rule.id}: the recording is too short to match")

    def score(self, window: np.ndarray) -> float:
        return float(np.sum(_norm(window) * self.t))


class CueDetector:
    """One call's listener for its cues. feed() takes the caller's 16 kHz audio and returns the rules that just fired
    (each at most once per call). Pure CPU: the caller agent runs it in the thread pool."""

    def __init__(self, templates: list[CueTemplate]) -> None:
        self.templates = templates
        self.pending = np.zeros(0, dtype=np.float32)
        self.hist: deque[np.ndarray] = deque(maxlen=max((t.n for t in templates), default=1))
        self.fired: set[str] = set()
        self.best: dict[str, float] = {t.rule.id: -1.0 for t in templates}  # for tuning thresholds (logged)

    def feed(self, pcm: bytes) -> list[CueRule]:
        if not self.templates:
            return []
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        self.pending = np.concatenate([self.pending, x])
        out: list[CueRule] = []
        while len(self.pending) >= N_FFT:
            self.hist.append(frames(self.pending[:N_FFT])[0])
            self.pending = self.pending[HOP:]
            for t in self.templates:
                if t.rule.id in self.fired or len(self.hist) < t.n:
                    continue
                s = t.score(np.stack(list(self.hist)[-t.n :]))
                self.best[t.rule.id] = max(self.best[t.rule.id], s)
                if s >= t.rule.threshold:
                    self.fired.add(t.rule.id)
                    out.append(t.rule)
        return out


class CueBook:
    """The loaded rules + templates (once, at start). A rule whose recording or prompt is missing is skipped."""

    def __init__(self, templates: list[CueTemplate]) -> None:
        self.templates = templates

    @classmethod
    def load(cls, rules_file: Path, cues_dir: Path, prompts_dir: Path | None = None) -> CueBook:
        out = []
        for rule in load_rules(rules_file):
            try:
                if rule.prompt and prompts_dir is not None and not (prompts_dir / f"{rule.prompt}.md").exists():
                    raise FileNotFoundError(f"prompt {rule.prompt}.md")
                out.append(CueTemplate(rule, read_wav(cues_dir / rule.audio)))
            except (OSError, ValueError) as e:
                log.warning("call cue skipped", extra={"cue": rule.id, "error": f"{type(e).__name__}: {e}"[:200]})
        if out:
            log.info("call cues loaded", extra={"cues": [t.rule.id for t in out]})
        return cls(out)

    def detector(self, direction: str) -> CueDetector:
        return CueDetector([t for t in self.templates if direction in t.rule.directions])
