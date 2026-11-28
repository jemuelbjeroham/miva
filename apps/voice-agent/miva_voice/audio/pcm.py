"""PCM helpers: int16 mono little-endian <-> float32 numpy, level, resample, mix."""

from __future__ import annotations

import numpy as np

_EPS = 1e-10


def to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def to_pcm(x: np.ndarray) -> bytes:
    return np.clip(np.round(x * 32768.0), -32768, 32767).astype("<i2").tobytes()


def dbfs(x: np.ndarray) -> float:
    if x.size == 0:
        return -120.0
    return float(20 * np.log10(np.sqrt(np.mean(np.square(x))) + _EPS))


def resample(x: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or x.size == 0:
        return x
    n = int(round(x.size * dst_rate / src_rate))
    return np.interp(np.linspace(0, x.size - 1, n), np.arange(x.size), x).astype(np.float32)


def mix(*xs: np.ndarray) -> np.ndarray:
    xs = tuple(x for x in xs if x.size)
    if not xs:
        return np.zeros(0, dtype=np.float32)
    n = max(x.size for x in xs)
    out = np.zeros(n, dtype=np.float32)
    for x in xs:
        out[: x.size] += x
    return np.clip(out, -1.0, 1.0)


def tone(freq: float, seconds: float, rate: int = 16_000, amp: float = 0.3) -> bytes:
    """Test helper: a sine tone as PCM."""
    t = np.arange(int(seconds * rate)) / rate
    return to_pcm(amp * np.sin(2 * np.pi * freq * t))


def silence(seconds: float, rate: int = 16_000) -> bytes:
    return bytes(2 * int(seconds * rate))
