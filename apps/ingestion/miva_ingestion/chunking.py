"""Chunkers.

- `recursive_chunks` (past incidents): LangChain's RecursiveCharacterTextSplitter: paragraphs, then lines, then
  words, so a ticket's description splits at natural seams.
- `semantic_chunks` (document text): sentences are embedded with their neighbours (`buffer`); where the distance
  between adjacent sentences jumps above the `percentile` of all distances, a new chunk starts. Bounded by
  min / max characters (an oversized piece falls back to the recursive splitter). The same algorithm as
  LangChain's experimental SemanticChunker, written here so it batches through our Embedder (one call per section,
  logged, rate-limited) without pulling langchain-experimental and langchain-community into the service.
- `table_chunks`: a table as markdown, in row groups with the header repeated, so a big table is searchable by row.
"""

from __future__ import annotations

import math
import re

from langchain_text_splitters import RecursiveCharacterTextSplitter

from .embedding import Embedder

_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])|\n{2,}|\n(?=\s*(?:[-*•]|\d+[.)])\s)")


def recursive_chunks(text: str, size: int, overlap: int) -> list[str]:
    text = text.strip()
    if not text:
        return []
    splitter = RecursiveCharacterTextSplitter(chunk_size=size, chunk_overlap=min(overlap, size // 2))
    return [c.strip() for c in splitter.split_text(text) if c.strip()]


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT.split(text) if s and s.strip()]


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _percentile(xs: list[float], p: float) -> float:
    s = sorted(xs)
    if not s:
        return 1.0
    k = (len(s) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


async def semantic_chunks(
    text: str,
    embedder: Embedder,
    *,
    percentile: float,
    buffer: int,
    min_chars: int,
    max_chars: int,
) -> list[str]:
    sents = sentences(text)
    if not sents:
        return []
    if len(sents) <= 2 or len(text) <= min_chars:
        return _bound([" ".join(sents)], min_chars, max_chars)
    groups = [" ".join(sents[max(0, i - buffer) : i + buffer + 1]) for i in range(len(sents))]
    vecs = await embedder.embed(groups)
    dist = [1 - _cos(vecs[i], vecs[i + 1]) for i in range(len(sents) - 1)]
    cut = _percentile(dist, percentile)
    chunks, cur = [], []
    for i, s in enumerate(sents):
        cur.append(s)
        size = sum(len(x) + 1 for x in cur)
        breakpoint_ = i < len(dist) and dist[i] > cut and size >= min_chars
        if breakpoint_ or size >= max_chars:
            chunks.append(" ".join(cur))
            cur = []
    if cur:
        chunks.append(" ".join(cur))
    return _bound(chunks, min_chars, max_chars)


def _bound(chunks: list[str], min_chars: int, max_chars: int) -> list[str]:
    """Fold a too-small tail into its neighbour; split anything still too big at natural seams."""
    merged: list[str] = []
    for c in chunks:
        if merged and len(c) < min_chars // 2 and len(merged[-1]) + len(c) < max_chars:
            merged[-1] = f"{merged[-1]} {c}"
        else:
            merged.append(c)
    out: list[str] = []
    for c in merged:
        out += recursive_chunks(c, max_chars, max_chars // 8) if len(c) > max_chars else [c]
    return out


def table_markdown(rows: list[list[str]], max_cell: int) -> str:
    def cell(x: str) -> str:
        x = " ".join(str(x or "").split()).replace("|", "/")
        return x if len(x) <= max_cell else x[: max_cell - 1] + "…"

    if not rows:
        return ""
    width = max(len(r) for r in rows)
    norm = [[cell(c) for c in r] + [""] * (width - len(r)) for r in rows]
    head, body = norm[0], norm[1:]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(r) + " |" for r in body]
    return "\n".join(lines)


def table_chunks(rows: list[list[str]], *, context: str, rows_per_chunk: int, max_cell: int) -> list[str]:
    """The table in row groups, header repeated, prefixed with what the document says about it."""
    if not rows:
        return []
    head, body = rows[0], rows[1:] or [[]]
    out = []
    for i in range(0, len(body), max(rows_per_chunk, 1)):
        md = table_markdown([head, *body[i : i + rows_per_chunk]], max_cell)
        out.append(f"{context}\n{md}".strip() if context else md)
    return out
