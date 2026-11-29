"""Structured Gemini calls for the incident agents (LangChain + langchain-google-genai).

Agents depend on the `StructuredLLM` protocol, so tests inject fakes and an agent without a model configured
degrades to its deterministic fallback. Model ids come only from `miva_config` (CLAUDE.md rule 9).
"""

from __future__ import annotations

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


def gemini_available(cfg: Settings) -> bool:
    return cfg.google_genai_use_vertexai or cfg.google_api_key is not None


class GeminiStructured:
    """One Gemini model with structured output. Created only when Gemini is configured."""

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
            kw["thinking_budget"] = caps.thinking_budget[role]
        if cfg.google_genai_use_vertexai:
            kw |= {"vertexai": True, "project": cfg.google_cloud_project, "location": cfg.google_cloud_location}
        elif cfg.google_api_key is not None:
            kw["google_api_key"] = cfg.google_api_key.get_secret_value()
        self.model = model
        self._chat = ChatGoogleGenerativeAI(**kw)

    async def generate(self, schema: type[T], system: str, user: str) -> T:
        from langchain_core.messages import HumanMessage, SystemMessage

        runnable = self._chat.with_structured_output(schema)
        started = time.perf_counter()
        info = {"model": self.model, "schema": schema.__name__, "prompt_chars": len(system) + len(user)}
        try:
            out = await runnable.ainvoke([SystemMessage(system), HumanMessage(user)])
            if not isinstance(out, schema):
                out = schema.model_validate(out)
        except Exception as e:
            log.warning("gemini call failed", extra={**info, "error": repr(e)[:300]})
            raise
        log.info("gemini answered", extra={**info, "ms": round((time.perf_counter() - started) * 1000)})
        return out
