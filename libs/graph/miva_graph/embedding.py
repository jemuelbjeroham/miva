"""Text -> vectors for the four collections (ingestion) and for queries (retrieval): one embedder for both.

`GeminiEmbedder` (gemini-embedding-2): no task_type on this model; the task goes in the text instead. Documents are
sent as "title: {title} | text: {content}" (queries, at retrieval: "task: search result | query: {q}"). Each text is
wrapped in its own Content, otherwise the model returns ONE aggregated vector for the whole list. Batched, a few
batches in flight, retried after the delay Google asks for on a 429. Vectors below 3072 dims come back normalised.

`HashEmbedder`: deterministic signed feature hashing of words (no network): tests, dry runs, offline evals. Lexical
similarity only, which is enough to exercise chunking and storage.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
import time
from typing import Protocol

from google import genai
from google.genai import types
from miva_config import Settings

log = logging.getLogger(__name__)
_WORD = re.compile(r"[a-z0-9]+")


def document_text(title: str, text: str) -> str:
    return f"title: {title or 'none'} | text: {text}"


def query_text(q: str) -> str:
    return f"task: search result | query: {q}"


class Embedder(Protocol):
    model: str
    dim: int

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashEmbedder:
    def __init__(self, dim: int = 768, model: str = "hash-embedder") -> None:
        self.dim, self.model = dim, model
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        words = _WORD.findall(text.lower())
        for a, b in zip(words, words[1:] + [""], strict=False):
            for tok, w in ((a, 1.0), (f"{a} {b}", 0.5)):
                h = int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=8).digest(), "big")
                v[h % self.dim] += w if (h >> 63) & 1 else -w
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]


def genai_client(cfg: Settings) -> genai.Client:
    if cfg.google_genai_use_vertexai:
        return genai.Client(vertexai=True, project=cfg.google_cloud_project, location=cfg.google_cloud_location)
    if cfg.google_api_key is None:
        raise RuntimeError("GOOGLE_API_KEY is not set in .env (or set GOOGLE_GENAI_USE_VERTEXAI=true)")
    return genai.Client(api_key=cfg.google_api_key.get_secret_value())


def retry_after(error: BaseException) -> float | None:
    text = repr(error)
    if "RESOURCE_EXHAUSTED" not in text and "429" not in text and "UNAVAILABLE" not in text and "503" not in text:
        return None
    m = re.search(r"retry in ([\d.]+)s", text) or re.search(r"retryDelay'?: '?(\d+)s", text)
    return float(m.group(1)) if m else 10.0


class GeminiEmbedder:
    def __init__(self, cfg: Settings, client: genai.Client | None = None, *, max_wait_s: float = 60.0) -> None:
        k = cfg.knowledge
        self.model, self.dim = cfg.gemini_embedding_model, k.embedding_dim
        self.batch, self.max_wait_s = k.embed_batch_size, max_wait_s
        self.client = client or genai_client(cfg)
        self.sem = asyncio.Semaphore(k.embed_concurrency)
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        t0 = time.perf_counter()
        batches = [texts[i : i + self.batch] for i in range(0, len(texts), self.batch)]
        out = await asyncio.gather(*(self._batch(b) for b in batches))
        vectors = [v for b in out for v in b]
        log.info(
            "embedded",
            extra={"texts": len(texts), "batches": len(batches), "model": self.model, "ms": _ms(t0)},
        )
        return vectors

    async def _batch(self, texts: list[str]) -> list[list[float]]:
        contents = [types.Content(parts=[types.Part.from_text(text=t)]) for t in texts]
        cfg = types.EmbedContentConfig(output_dimensionality=self.dim)
        for attempt in range(4):
            async with self.sem:
                try:
                    self.calls += 1
                    res = await self.client.aio.models.embed_content(model=self.model, contents=contents, config=cfg)
                    vecs = [list(e.values or []) for e in res.embeddings or []]
                    if len(vecs) != len(texts) or any(len(v) != self.dim for v in vecs):
                        raise RuntimeError(f"embedding shape mismatch: {len(vecs)} vectors for {len(texts)} texts")
                    return vecs
                except Exception as e:
                    wait = retry_after(e)
                    if wait is None or attempt == 3 or wait > self.max_wait_s:
                        raise
                    log.warning(
                        "embedding rate limited: retrying", extra={"wait_s": round(wait, 1), "try": attempt + 1}
                    )
            await asyncio.sleep(wait * (attempt + 1))
        raise AssertionError("unreachable")


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
