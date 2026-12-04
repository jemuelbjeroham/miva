"""google-genai client factory (Vertex via ADC, or Gemini API key). Model IDs come from miva_config only."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Any

from google import genai
from miva_config import Settings

log = logging.getLogger(__name__)


@lru_cache
def _client(vertex: bool, project: str, location: str, api_key: str | None) -> genai.Client:
    if vertex:
        return genai.Client(vertexai=True, project=project, location=location)
    return genai.Client(api_key=api_key)


def genai_client(cfg: Settings) -> genai.Client:
    key = cfg.google_api_key.get_secret_value() if cfg.google_api_key else None
    return _client(cfg.google_genai_use_vertexai, cfg.google_cloud_project, cfg.google_cloud_location, key)


# ------------------------------------------------------------------ pacing + one retry on a rate limit
class _Pacer:
    """Spaces requests to one model (per process) to stay under its per-minute quota (`llm.requests_per_minute`)."""

    def __init__(self, rpm: int) -> None:
        self.gap = 60.0 / rpm if rpm > 0 else 0.0
        self.next = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> None:
        if not self.gap:
            return
        async with self.lock:
            now = time.monotonic()
            delay = self.next - now
            self.next = max(now, self.next) + self.gap
        if delay > 0:
            await asyncio.sleep(delay)


_PACERS: dict[tuple[str, int], _Pacer] = {}


def retry_after(error: BaseException) -> float | None:
    """Seconds Google asks us to wait on a 429 (RESOURCE_EXHAUSTED), or None if it is not a rate limit."""
    text = repr(error)
    if "RESOURCE_EXHAUSTED" not in text and "429" not in text:
        return None
    m = re.search(r"retry in ([\d.]+)s", text) or re.search(r"retryDelay'?: '?(\d+)s", text)
    return float(m.group(1)) if m else 30.0


async def generate(cfg: Settings, *, model: str, **kw: Any) -> Any:
    """`generate_content`, paced per model, retried once after the delay Google asks for on a 429."""
    pacer = _PACERS.setdefault((model, cfg.llm.requests_per_minute), _Pacer(cfg.llm.requests_per_minute))
    for attempt in (1, 2):
        await pacer.wait()
        try:
            return await genai_client(cfg).aio.models.generate_content(model=model, **kw)
        except Exception as e:
            wait = retry_after(e)
            if attempt == 1 and wait is not None and wait <= cfg.llm.rate_limit_wait_s:
                log.warning("gemini rate limited: retrying once", extra={"model": model, "wait_s": round(wait, 1)})
                await asyncio.sleep(wait)
                continue
            raise
    raise AssertionError("unreachable")


async def generate_stream(cfg: Settings, *, model: str, **kw: Any) -> AsyncIterator[Any]:
    """`generate_content_stream`, paced per model. A 429 before the first chunk is retried once after the delay
    Google asks for; once chunks have been yielded a failure is raised (the caller has already shown them)."""
    pacer = _PACERS.setdefault((model, cfg.llm.requests_per_minute), _Pacer(cfg.llm.requests_per_minute))
    for attempt in (1, 2):
        await pacer.wait()
        yielded = False
        try:
            stream = await genai_client(cfg).aio.models.generate_content_stream(model=model, **kw)
            async for chunk in stream:
                yielded = True
                yield chunk
            return
        except Exception as e:
            wait = retry_after(e)
            if not yielded and attempt == 1 and wait is not None and wait <= cfg.llm.rate_limit_wait_s:
                log.warning("gemini rate limited: retrying once", extra={"model": model, "wait_s": round(wait, 1)})
                await asyncio.sleep(wait)
                continue
            raise
