"""Keyframe change detection with three cheap signals (computed in the thread pool):

- pHash (64 bits)              layout changes; robust to compression noise
- colour thumbnail (32x18 RGB) colour / block changes pHash misses (same-template slides score <= 8 bits)
- fine change ratio (320x180)  share of pixels that changed by > 24 grey levels: catches new text / log lines

A frame becomes a keyframe when it differs from the last keyframe on ANY signal, has *settled* (`settle_frames`
consecutive frames agree on ALL signals: skips scrolls and transitions), and `min_interval_s` has passed
(the settled frame stays pending, so the final state of a fast sequence is never lost). Share start always
saves the first settled frame.
"""

from __future__ import annotations

from dataclasses import dataclass

import imagehash
import numpy as np
from PIL import Image

from .frames import Frame

_FINE_LEVEL = 24


@dataclass(slots=True, frozen=True)
class Signature:
    hash: imagehash.ImageHash
    thumb: np.ndarray  # 18x32x3 float32
    fine: np.ndarray  # 180x320 int16


@dataclass(slots=True, frozen=True)
class Distance:
    bits: int
    color: float  # mean abs diff, 0..255
    fine: float  # 0..1 share of changed pixels


def phash(img: Image.Image) -> imagehash.ImageHash:
    small = img.convert("L")
    small.thumbnail((256, 256))
    return imagehash.phash(small)


def signature(img: Image.Image) -> Signature:
    rgb = img.convert("RGB")
    return Signature(
        phash(rgb),
        np.asarray(rgb.resize((32, 18)), dtype=np.float32),
        np.asarray(rgb.convert("L").resize((320, 180)), dtype=np.int16),
    )


def distance(a: Signature, b: Signature) -> Distance:
    return Distance(
        int(a.hash - b.hash),
        float(np.mean(np.abs(a.thumb - b.thumb))),
        float(np.mean(np.abs(a.fine - b.fine) > _FINE_LEVEL)),
    )


@dataclass(slots=True)
class Decision:
    save: bool
    signature: Signature
    reason: str


class ChangeDetector:
    def __init__(
        self,
        *,
        threshold: int = 8,
        color_threshold: float = 8.0,
        fine_ratio: float = 0.002,
        settle_frames: int = 3,
        min_interval_s: float = 3.0,
    ) -> None:
        self.threshold, self.color_threshold, self.fine_ratio = threshold, color_threshold, fine_ratio
        self.settle_frames, self.min_interval_s = settle_frames, min_interval_s
        self.last_saved: Signature | None = None
        self._last_saved_mono: float | None = None
        self._candidate: Signature | None = None
        self._streak = 0

    def reset(self) -> None:
        """Share stopped: the next share starts fresh and saves its first settled frame."""
        self.last_saved, self._last_saved_mono, self._candidate, self._streak = None, None, None, 0

    def _same(self, d: Distance) -> bool:  # strict: used for settling
        return d.bits <= self.threshold // 2 and d.color <= self.color_threshold / 2 and d.fine <= self.fine_ratio / 2

    def _changed(self, d: Distance) -> bool:  # any signal: used against the last keyframe
        return d.bits > self.threshold or d.color > self.color_threshold or d.fine > self.fine_ratio

    def observe(self, frame: Frame, mono: float, sig: Signature | None = None) -> Decision:
        sig = sig if sig is not None else signature(frame.image)
        if self._candidate is not None and self._same(distance(sig, self._candidate)):
            self._streak += 1
        else:
            self._candidate, self._streak = sig, 1
        if self._streak < self.settle_frames:
            return Decision(False, sig, "settling")
        if self.last_saved is not None and not self._changed(distance(self._candidate, self.last_saved)):
            return Decision(False, sig, "unchanged")
        if self._last_saved_mono is not None and mono - self._last_saved_mono < self.min_interval_s:
            return Decision(False, sig, "rate limited")
        reason = "share start" if self.last_saved is None else "changed"
        self.last_saved, self._last_saved_mono = self._candidate, mono
        return Decision(True, sig, reason)
