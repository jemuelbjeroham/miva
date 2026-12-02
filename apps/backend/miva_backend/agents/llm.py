"""Structured Gemini calls for the incident agents (LangChain + langchain-google-genai).

Agents depend on the `StructuredLLM` protocol, so tests inject fakes and an agent without a model configured
degrades to its deterministic fallback. Model ids come only from `miva_config` (CLAUDE.md rule 9).
"""

from __future__ import annotations

import asyncio
import base64
import re
import time
from functools import cache
from pathlib import Path
from typing import Protocol, TypeVar

from miva_config import Settings
from miva_observability import get_logger
from pydantic import BaseModel

log = get_logger(__name__)
T = TypeVar("T", bound=BaseModel)
PROMPTS = Path(__file__).parent / "prompts"


class StructuredLLM(Protocol):
    async def generate(self, schema: type[T], system: str, user: str) -> T: ...


@cache
def load_prompt(name: str) -> str:
    """prompts/<name>.md, minus the leading `<!-- version -->` comment line."""
    text = (PROMPTS / f"{name}.md").read_text()
    return "\n".join(line for line in text.splitlines() if not line.startswith("<!--")).strip()


class _Pacer:
    """Spaces requests to one model so a burst (an eval run, an incident storm) stays under its per-minute quota."""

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


def _pacer(model: str, rpm: int) -> _Pacer:
    return _PACERS.setdefault((model, rpm), _Pacer(rpm))


def retry_after(error: BaseException) -> float | None:
    """Seconds Google asks us to wait on a 429 (RESOURCE_EXHAUSTED), or None if it is not a rate limit."""
    text = repr(error)
    if "RESOURCE_EXHAUSTED" not in text and "429" not in text:
        return None
    m = re.search(r"retry in ([\d.]+)s", text) or re.search(r"retryDelay'?: '?(\d+)s", text)
    return float(m.group(1)) if m else 30.0


def gemini_available(cfg: Settings) -> bool:
    return cfg.google_genai_use_vertexai or cfg.google_api_key is not None


class GeminiStructured:
    """One Gemini model with structured output. Created only when Gemini is configured. Can also be shown images
    (`images=[(bytes, mime)]`, e.g. a diagram from a retrieved document) next to the text."""

    accepts_images = True

    def __init__(self, model: str, cfg: Settings, temperature: float = 0.2, *, role: str | None = None) -> None:
        from langchain_google_genai import ChatGoogleGenerativeAI

        caps = cfg.llm
        kw: dict = {
            "model": model,
            "temperature": temperature,
            "max_retries": caps.max_retries,
            "timeout": caps.timeout_s,
            "max_output_tokens": caps.max_output_tokens,
        }
        if role is not None and role in caps.thinking_budget:
            budget = caps.thinking_budget[role]
            if budget > 0:
                kw["thinking_budget"] = budget
            else:  # some models cannot turn thinking off: ask for the least they allow
                kw["thinking_level"] = "minimal"
        if cfg.google_genai_use_vertexai:
            kw |= {"vertexai": True, "project": cfg.google_cloud_project, "location": cfg.google_cloud_location}
        elif cfg.google_api_key is not None:
            kw["google_api_key"] = cfg.google_api_key.get_secret_value()
        self.model = model
        self._chat = ChatGoogleGenerativeAI(**kw)
        self._pacer = _pacer(model, caps.requests_per_minute)
        self._max_wait = caps.rate_limit_wait_s

    async def generate(
        self, schema: type[T], system: str, user: str, *, images: list[tuple[bytes, str]] | None = None
    ) -> T:
        from langchain_core.messages import HumanMessage, SystemMessage

        runnable = self._chat.with_structured_output(schema)
        started = time.perf_counter()
        info = {
            "model": self.model, "schema": schema.__name__, "prompt_chars": len(system) + len(user),
            "images": len(images or []),
        }  # fmt: skip
        content: str | list = user
        if images:
            content = [{"type": "text", "text": user}] + [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}
                for data, mime in images
            ]
        msgs = [SystemMessage(system), HumanMessage(content)]
        for attempt in (1, 2):
            await self._pacer.wait()
            try:
                out = await runnable.ainvoke(msgs)
                if not isinstance(out, schema):
                    out = schema.model_validate(out)
                break
            except Exception as e:
                wait = retry_after(e)
                if attempt == 1 and wait is not None and wait <= self._max_wait:
                    log.warning("gemini rate limited: retrying once", extra={**info, "wait_s": round(wait, 1)})
                    await asyncio.sleep(wait)
                    continue
                log.warning("gemini call failed", extra={**info, "error": repr(e)[:300]})
                raise
        log.info("gemini answered", extra={**info, "ms": round((time.perf_counter() - started) * 1000)})
        return out
