"""DTMF keypad tones: make one (a simulated call: MIVA's "key press" is heard on the line) and hear one (the phone
simulator's tone detector, Goertzel on 30 ms blocks). Real calls never use `tone`: the phone edge presses keys on
the phone itself (HFP AT+VTS)."""

from __future__ import annotations

import numpy as np

LOW = (697, 770, 852, 941)
HIGH = (1209, 1336, 1477, 1633)
KEYS = ("123A", "456B", "789C", "*0#D")  # KEYS[row][col]: row = LOW, col = HIGH


def tone(key: str, rate: int, ms: int = 200, level: float = 0.35) -> bytes:
    """One key's tone (s16le mono) followed by 60 ms of silence."""
    row = next(i for i, r in enumerate(KEYS) if key.upper() in r)
    col = KEYS[row].index(key.upper())
    t = np.arange(int(rate * ms / 1000)) / rate
    wave = level * (np.sin(2 * np.pi * LOW[row] * t) + np.sin(2 * np.pi * HIGH[col] * t))
    gap = np.zeros(int(rate * 0.06))
    return (np.concatenate([wave, gap]) * 32767).astype("<i2").tobytes()


class ToneDetector:
    """Feed it audio; it returns each key once per tone burst (two 30 ms blocks in a row)."""

    def __init__(self, rate: int, block_ms: int = 30) -> None:
        self.rate, self.n = rate, int(rate * block_ms / 1000)
        t = np.arange(self.n) / rate
        self.probe = np.exp(-2j * np.pi * np.outer(np.array(LOW + HIGH, dtype=np.float64), t))  # 8 x n
        self.buf = np.zeros(0, dtype=np.float32)
        self.last: str | None = None
        self.run = 0
        self.reported = False

    def feed(self, pcm: bytes) -> list[str]:
        self.buf = np.concatenate([self.buf, np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768])
        out = []
        while len(self.buf) >= self.n:
            block, self.buf = self.buf[: self.n], self.buf[self.n :]
            key = self._key(block)
            if key is not None and key == self.last:
                self.run += 1
            else:
                self.run, self.reported = (1 if key else 0), False
            self.last = key
            if key is not None and self.run >= 2 and not self.reported:
                self.reported = True
                out.append(key)
        return out

    def _key(self, x: np.ndarray) -> str | None:
        energy = float(np.sum(x.astype(np.float64) ** 2))
        if energy < 1e-4 * self.n:  # too quiet
            return None
        p = np.abs(self.probe @ x) ** 2 * 2 / self.n  # each probe's share of the block's energy
        low, high = p[:4], p[4:]
        r, c = int(np.argmax(low)), int(np.argmax(high))
        lo, hi = np.sort(low), np.sort(high)
        if lo[-1] < 8 * lo[-2] or hi[-1] < 8 * hi[-2]:  # one clear tone in each group
            return None
        if low[r] + high[c] < 0.5 * energy:  # the two tones are most of the sound (not a voice)
            return None
        return KEYS[r][c]
