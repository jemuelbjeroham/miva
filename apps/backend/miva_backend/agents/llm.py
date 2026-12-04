"""Structured model calls for the incident agents (LangChain: langchain-google-genai, langchain-openai).

Which model an agent uses comes only from `miva_config` (`Settings.models`, AgentModels: a primary and a fallback,
each `{provider, model}`; CLAUDE.md rule 9). `agent_llm(role, cfg)` builds it:

    provider == "gemini"  -> GeminiStructured   (GOOGLE_API_KEY, or Vertex)
    provider == "openai"  -> OpenAIStructured   (OPENAI_API_KEY)

and wraps primary + fallback in `FallbackLLM`: the primary answers; when it refuses (quota / rate limit, outage,
timeout) the fallback answers the same request. After a quota refusal the primary rests until Google's retry time
(at most `llm.fallback_cooldown_s`) so every call does not pay a refused round trip first.

Agents depend on the `StructuredLLM` protocol, so tests inject fakes and an agent without any usable model
degrades to its deterministic path.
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
from miva_config.config import AgentModel, ModelChoice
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


def _reasoning_effort(role: str | None, cfg: Settings) -> str:
    """OpenAI reasoning models: the same per-role thinking cap as Gemini, as an effort level."""
    budget = cfg.llm.thinking_budget.get(role or "", 0)
    return "medium" if budget >= 1024 else "low"


def _image_content(user: str, images: list[tuple[bytes, str]] | None) -> str | list:
    if not images:
        return user
    return [{"type": "text", "text": user}] + [
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}
        for data, mime in images
    ]


class OpenAIStructured:
    """One OpenAI model with structured output (function calling: MIVA's schemas use optional fields and maps that
    OpenAI's strict JSON-schema mode rejects; the result is validated by the Pydantic schema either way)."""

    accepts_images = True

    def __init__(self, model: str, cfg: Settings, *, role: str | None = None) -> None:
        from langchain_openai import ChatOpenAI

        if cfg.openai_api_key is None:
            raise LLMUnavailable("OPENAI_API_KEY is not set")
        caps = cfg.llm
        self.model = model
        self._chat = ChatOpenAI(
            model=model,
            api_key=cfg.openai_api_key.get_secret_value(),
            timeout=caps.timeout_s,
            max_retries=caps.max_retries,
            max_tokens=caps.max_output_tokens,
            reasoning_effort=_reasoning_effort(role, cfg),
            # The Responses API: newer models (gpt-6-luna) call functions over Chat Completions only with reasoning
            # off; through Responses, structured output and reasoning work together on every model.
            use_responses_api=True,
        )

    async def generate(
        self, schema: type[T], system: str, user: str, *, images: list[tuple[bytes, str]] | None = None
    ) -> T:
        from langchain_core.messages import HumanMessage, SystemMessage

        runnable = self._chat.with_structured_output(schema, method="function_calling")
        started = time.perf_counter()
        info = {"model": self.model, "schema": schema.__name__, "prompt_chars": len(system) + len(user)}
        try:
            out = await runnable.ainvoke([SystemMessage(system), HumanMessage(_image_content(user, images))])
            if not isinstance(out, schema):
                out = schema.model_validate(out)
        except Exception as e:
            log.warning("openai call failed", extra={**info, "error": repr(e)[:300]})
            raise
        log.info("openai answered", extra={**info, "ms": round((time.perf_counter() - started) * 1000)})
        return out


class LLMUnavailable(RuntimeError):
    """The provider of a configured model cannot be used here (no key, provider not configured)."""


def provider_ready(choice: ModelChoice, cfg: Settings) -> bool:
    if choice.provider == "gemini":
        return gemini_available(cfg)
    if choice.provider == "openai":
        return cfg.openai_api_key is not None
    return False


def build_llm(choice: ModelChoice, cfg: Settings, *, role: str | None = None) -> StructuredLLM:
    """The client for one configured model: Gemini or OpenAI, as `choice.provider` says."""
    if not provider_ready(choice, cfg):
        raise LLMUnavailable(f"{choice.provider} is not configured for {choice.model}")
    if choice.provider == "gemini":
        return GeminiStructured(choice.model, cfg, role=role)
    if choice.provider == "openai":
        return OpenAIStructured(choice.model, cfg, role=role)
    raise LLMUnavailable(f"unknown provider {choice.provider!r}")


class FallbackLLM:
    """The primary model; the fallback model when the primary refuses or fails. A schema the fallback cannot fill
    either still raises: the agent then takes its deterministic path, as with any model failure."""

    def __init__(
        self,
        primary: StructuredLLM,
        fallback: StructuredLLM,
        *,
        role: str | None = None,
        cooldown_s: float = 900.0,
        clock=time.monotonic,
    ) -> None:
        self.primary, self.fallback, self.role = primary, fallback, role
        self.cooldown_s, self.clock = cooldown_s, clock
        self.primary_rests_until = 0.0
        self.model = getattr(primary, "model", "?")
        self.accepts_images = bool(getattr(primary, "accepts_images", False))

    @staticmethod
    async def _call(llm: StructuredLLM, schema: type[T], system: str, user: str, images) -> T:
        if images and getattr(llm, "accepts_images", False):
            return await llm.generate(schema, system, user, images=images)  # type: ignore[call-arg]
        return await llm.generate(schema, system, user)

    async def generate(
        self, schema: type[T], system: str, user: str, *, images: list[tuple[bytes, str]] | None = None
    ) -> T:
        info = {
            "role": self.role, "primary": getattr(self.primary, "model", "?"),
            "fallback": getattr(self.fallback, "model", "?"),
        }  # fmt: skip
        if self.clock() >= self.primary_rests_until:
            try:
                return await self._call(self.primary, schema, system, user, images)
            except Exception as e:  # noqa: BLE001 - any refusal of the primary: the fallback answers instead
                wait = retry_after(e)
                if wait is not None:  # quota / rate limit: rest the primary instead of asking it every time
                    self.primary_rests_until = self.clock() + min(wait, self.cooldown_s)
                log.warning(
                    "model fallback: primary refused",
                    extra={**info, "quota": wait is not None, "rest_s": round(min(wait or 0, self.cooldown_s)),
                           "error": type(e).__name__},
                )  # fmt: skip
        else:
            log.info("model fallback: primary resting", extra=info)
        return await self._call(self.fallback, schema, system, user, images)


def agent_llm(role: str, cfg: Settings) -> StructuredLLM | None:
    """The model an agent uses (`cfg.models.<role>`): primary with its fallback, whichever of them can be built
    here, or None (no key for either: the agent takes its deterministic path)."""
    spec: AgentModel = cfg.models.for_role(role)
    built = []
    for choice in (spec.primary, spec.fallback):
        if choice is None:
            continue
        if not provider_ready(choice, cfg):
            log.info("agent model skipped: provider not configured",
                     extra={"role": role, "provider": choice.provider, "model": choice.model})  # fmt: skip
            continue
        built.append(build_llm(choice, cfg, role=role))
    if not built:
        log.warning("agent has no usable model", extra={"role": role})
        return None
    if len(built) == 1:
        return built[0]
    log.info("agent model with fallback",
             extra={"role": role, "primary": spec.primary.model, "fallback": spec.fallback.model})  # type: ignore[union-attr]  # fmt: skip
    return FallbackLLM(built[0], built[1], role=role, cooldown_s=cfg.llm.fallback_cooldown_s)
