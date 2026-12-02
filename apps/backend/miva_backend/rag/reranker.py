"""Rerankers: how relevant is each retrieved passage to the query (0..1)? The vector index finds candidates by
embedding similarity; the reranker reads each (query, passage) pair together and orders them properly.

- `CrossEncoderReranker`: a local cross-encoder (sentence-transformers, model id `rerank_model` in config.py, an
  MS MARCO passage-ranking model). Weights load ONCE at backend start (`warm()`, on a worker thread) and every
  prediction runs on the thread pool: no network at run time once the model is cached. Raw logits go through a
  sigmoid so the floor in config is a probability-like relevance. Needs the optional `matcher` extra; if the
  weights cannot load it falls back to the lexical reranker for good and says so in the logs.
- `LexicalReranker`: the share of the query's content words found in the passage (normalised words, synonyms).
  No dependencies: tests, offline evals, and the fallback.
Each reranker carries its own relevance floors (a lexical score and a cross-encoder score are not comparable).
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable, Sequence
from typing import Protocol

from miva_observability import get_logger

from ..tickets.matcher import tokens

log = get_logger(__name__)


class Reranker(Protocol):
    name: str
    doc_floor: float  # a document chunk must score at least this to count as relevant
    incident_floor: float  # a past incident chunk must score at least this

    async def warm(self) -> bool: ...
    async def scores(self, query: str, passages: Sequence[str]) -> list[float]: ...


class LexicalReranker:
    name = "lexical"

    def __init__(self, floor: float = 0.2) -> None:
        self.doc_floor = self.incident_floor = floor

    async def warm(self) -> bool:
        return True

    async def scores(self, query: str, passages: Sequence[str]) -> list[float]:
        q = tokens(query)
        if not q:
            return [0.0 for _ in passages]
        return [round(len(q & tokens(p)) / len(q), 4) for p in passages]


def _sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-x)) if x >= 0 else math.exp(x) / (1 + math.exp(x))


class CrossEncoderReranker:
    name = "cross_encoder"

    def __init__(
        self,
        model_id: str,
        *,
        doc_floor: float,
        incident_floor: float,
        fallback: Reranker,
        loader: Callable[[str], object] | None = None,
    ) -> None:
        self.model_id, self._doc_floor, self._incident_floor, self.fallback = (
            model_id,
            doc_floor,
            incident_floor,
            fallback,
        )
        self._loader = loader or _load_cross_encoder
        self._model: object | None = None
        self._failed = False
        self._lock = asyncio.Lock()

    @property
    def active(self) -> Reranker:
        return self.fallback if self._failed else self

    @property
    def doc_floor(self) -> float:  # the floor of whichever reranker actually scores
        return self.fallback.doc_floor if self._failed else self._doc_floor

    @property
    def incident_floor(self) -> float:
        return self.fallback.incident_floor if self._failed else self._incident_floor

    async def warm(self) -> bool:
        return await self._ensure() is not None

    async def _ensure(self) -> object | None:
        async with self._lock:
            if self._model is None and not self._failed:
                t0 = time.perf_counter()
                try:
                    self._model = await asyncio.to_thread(self._loader, self.model_id)
                    log.info("reranker loaded", extra={"model": self.model_id, "ms": _ms(t0)})
                except Exception as e:  # noqa: BLE001 - degrade to the lexical reranker, never block retrieval
                    self._failed = True
                    log.error(
                        "cross-encoder reranker unavailable: using the lexical reranker",
                        extra={"model": self.model_id, "error": f"{type(e).__name__}: {str(e)[:200]}"},
                    )
            return self._model

    async def scores(self, query: str, passages: Sequence[str]) -> list[float]:
        if not passages:
            return []
        model = await self._ensure()
        if model is None:
            return await self.fallback.scores(query, passages)
        t0 = time.perf_counter()
        raw = await asyncio.to_thread(model.predict, [(query, p) for p in passages])  # type: ignore[attr-defined]
        vals = [float(x) for x in raw]
        if any(v < 0 or v > 1 for v in vals):  # logits (MS MARCO models): squash to 0..1
            vals = [_sigmoid(v) for v in vals]
        log.debug("reranked", extra={"pairs": len(passages), "ms": _ms(t0)})
        return [round(v, 4) for v in vals]


def _load_cross_encoder(model_id: str) -> object:
    from sentence_transformers import CrossEncoder  # optional extra: uv sync --extra matcher

    return CrossEncoder(model_id)


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
