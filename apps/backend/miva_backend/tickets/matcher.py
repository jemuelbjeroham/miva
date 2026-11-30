"""Duplicate-issue matcher: how alike is a new report to each open ticket on the same channel (0..1)?

- `CrossEncoderMatcher`: a local cross-encoder (sentence-transformers, model id `ticket_matcher_model` in
  config.py) reads each (report, ticket) pair together and scores semantic similarity. Runs on the CPU thread
  pool; no network at run time once the model is cached. Needs the optional `matcher` extra.
- `LexicalMatcher`: token overlap (Dice) on normalised words. No dependencies; used offline, in tests, and when
  the cross-encoder is not installed or fails to load.
The threshold that turns a score into "same issue" lives with each matcher; the ticket desk only compares.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable, Sequence
from typing import Protocol

from miva_observability import get_logger

log = get_logger(__name__)


class IssueMatcher(Protocol):
    name: str
    threshold: float

    async def warm(self) -> bool: ...  # load anything heavy at application start
    async def scores(self, issue: str, candidates: Sequence[str]) -> list[float]: ...


# --------------------------------------------------------------------------------------------- lexical
_STOP = frozenset(
    "a an the on of in at to for and or is are was were be been it its this that there here with from by as "
    "we i you they he she our my your their since about just now still all any some no not yet ago minutes "
    "minute seconds hour hours".split()
)
_SYNONYMS = {
    "blank": "black",
    "dark": "black",
    "frozen": "freeze",
    "stuck": "freeze",
    "mute": "silence",
    "muted": "silence",
    "silent": "silence",
    "quiet": "silence",
    "audio": "sound",
    "picture": "video",
    "image": "video",
    "screen": "video",
}
_WORD = re.compile(r"[a-z0-9]+")
_SIDE = re.compile(r"\bside\s*([ab])\b", re.I)
_CHANNEL_ID = re.compile(r"\bch[-\s]?\d+\b", re.I)


def sides(text: str) -> set[str]:
    """Which output (A / B) a text is about: {"A"}, {"B"}, both, or none."""
    return {m.upper() for m in _SIDE.findall(text)}


def side_conflict(a: str, b: str) -> bool:
    """Both texts name a side and they differ: different outputs, never the same issue (decided by code)."""
    sa, sb = sides(a), sides(b)
    return bool(sa and sb and not sa & sb)


def tokens(text: str) -> set[str]:
    """Content words, normalised. Channel ids and sides are left out: every candidate shares the channel, and the
    side is compared by `side_conflict`, so neither may inflate a score."""
    text = _SIDE.sub(" ", _CHANNEL_ID.sub(" ", text.lower()))
    out = set()
    for w in _WORD.findall(text):
        if w in _STOP or len(w) < 2:
            continue
        w = _SYNONYMS.get(w, w)
        out.add(w[:-1] if len(w) > 4 and w.endswith("s") else w)
    return out


class LexicalMatcher:
    name = "lexical"

    def __init__(self, threshold: float = 0.5) -> None:
        self.threshold = threshold

    async def warm(self) -> bool:
        return True  # nothing to load

    async def scores(self, issue: str, candidates: Sequence[str]) -> list[float]:
        a = tokens(issue)
        out = []
        for c in candidates:
            b = tokens(c)
            out.append(round(2 * len(a & b) / (len(a) + len(b)), 4) if a and b else 0.0)
        return out


# --------------------------------------------------------------------------------------------- cross-encoder
class CrossEncoderMatcher:
    """The weights are loaded ONCE, when the backend starts (`warm()`, called by the composition root, in a worker
    thread), and stay in memory for every ticket after that. If they cannot load, it falls back to `fallback` for
    good and says so in the logs, so a missing model degrades the dedupe instead of blocking ticket creation."""

    name = "cross_encoder"

    def __init__(
        self,
        model_id: str,
        threshold: float,
        fallback: IssueMatcher,
        *,
        loader: Callable[[str], object] | None = None,
    ) -> None:
        self.model_id, self.threshold, self.fallback = model_id, threshold, fallback
        self._loader = loader or _load_cross_encoder
        self._model: object | None = None
        self._failed = False
        self._lock = asyncio.Lock()

    async def warm(self) -> bool:
        """Load the weights now (application start). True when the cross-encoder is ready."""
        return await self._ensure() is not None

    async def _ensure(self) -> object | None:
        async with self._lock:
            if self._model is None and not self._failed:
                t0 = time.perf_counter()
                try:
                    self._model = await asyncio.to_thread(self._loader, self.model_id)
                    log.info("cross-encoder loaded", extra={"model": self.model_id, "ms": _ms(t0)})
                except Exception as e:  # noqa: BLE001 - degrade to the lexical matcher, never block a ticket
                    self._failed = True
                    log.error(
                        "cross-encoder unavailable: using the lexical matcher",
                        extra={"model": self.model_id, "error": f"{type(e).__name__}: {str(e)[:200]}"},
                    )
            return self._model

    @property
    def active(self) -> IssueMatcher:
        return self.fallback if self._failed else self

    async def scores(self, issue: str, candidates: Sequence[str]) -> list[float]:
        if not candidates:
            return []
        model = await self._ensure()
        if model is None:
            return await self.fallback.scores(issue, candidates)
        t0 = time.perf_counter()
        raw = await asyncio.to_thread(model.predict, [(issue, c) for c in candidates])  # type: ignore[attr-defined]
        out = [round(min(1.0, max(0.0, float(x))), 4) for x in raw]
        log.debug("cross-encoder scored", extra={"pairs": len(candidates), "ms": _ms(t0)})
        return out


def _load_cross_encoder(model_id: str) -> object:
    from sentence_transformers import CrossEncoder  # optional extra: uv sync --extra matcher

    return CrossEncoder(model_id)


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)


def threshold_of(m: IssueMatcher) -> float:
    """The threshold of the matcher that actually scored (the fallback has its own)."""
    active = getattr(m, "active", m)
    return active.threshold
