"""Agent models from config: the provider picks the client, the fallback answers when the primary refuses."""

from __future__ import annotations

import pytest
from miva_backend.agents.llm import (
    FallbackLLM,
    GeminiStructured,
    LLMUnavailable,
    OpenAIStructured,
    agent_llm,
    build_llm,
)
from miva_config import Settings
from miva_config.config import ModelChoice
from pydantic import BaseModel, SecretStr


class Out(BaseModel):
    answer: str


class Fake:
    def __init__(self, name: str, error: Exception | None = None, accepts_images: bool = False) -> None:
        self.model, self.error, self.calls, self.accepts_images = name, error, [], accepts_images

    async def generate(self, schema, system, user, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return schema(answer=self.model)


QUOTA = RuntimeError("429 RESOURCE_EXHAUSTED ... 'retryDelay': '42158s'")


def cfg(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


async def test_the_primary_answers_when_it_can():
    llm = FallbackLLM(Fake("gemini"), fb := Fake("nano"), role="executor")
    assert (await llm.generate(Out, "s", "u")).answer == "gemini"
    assert fb.calls == []


async def test_a_quota_refusal_falls_back_and_rests_the_primary():
    t = [0.0]
    primary = Fake("gemini", QUOTA)
    llm = FallbackLLM(primary, Fake("nano"), role="executor", cooldown_s=900, clock=lambda: t[0])
    assert (await llm.generate(Out, "s", "u")).answer == "nano"
    assert llm.primary_rests_until == 900  # capped: Google asked for 42158 s
    t[0] = 100
    assert (await llm.generate(Out, "s", "u")).answer == "nano"
    assert len(primary.calls) == 1  # not asked again while resting
    t[0] = 901
    primary.error = None
    assert (await llm.generate(Out, "s", "u")).answer == "gemini"


async def test_any_primary_failure_falls_back_but_a_failing_fallback_still_raises():
    llm = FallbackLLM(Fake("gemini", TimeoutError()), Fake("nano", ValueError("bad schema")))
    with pytest.raises(ValueError):
        await llm.generate(Out, "s", "u")
    assert llm.primary_rests_until == 0  # not a quota error: no rest


async def test_images_go_only_to_a_model_that_takes_them():
    primary, fb = Fake("gemini", QUOTA, accepts_images=True), Fake("nano", accepts_images=False)
    await FallbackLLM(primary, fb).generate(Out, "s", "u", images=[(b"x", "image/png")])
    assert primary.calls == [{"images": [(b"x", "image/png")]}] and fb.calls == [{}]


def test_the_provider_in_config_picks_the_client():
    c = cfg(google_api_key=SecretStr("g"), openai_api_key=SecretStr("o"))
    assert isinstance(build_llm(ModelChoice(provider="gemini", model="gemini-3.5-flash-lite"), c), GeminiStructured)
    assert isinstance(build_llm(ModelChoice(provider="openai", model="gpt-5-nano"), c), OpenAIStructured)
    with pytest.raises(LLMUnavailable):
        build_llm(ModelChoice(provider="openai", model="gpt-5-nano"), cfg(google_api_key=SecretStr("g")))


def test_agent_llm_wraps_primary_and_fallback_from_config():
    both = agent_llm("troubleshooting", cfg(google_api_key=SecretStr("g"), openai_api_key=SecretStr("o")))
    assert isinstance(both, FallbackLLM)
    assert (both.primary.model, both.fallback.model) == ("gemini-3.8-flash", "gpt-6-luna")
    ex = agent_llm("executor", cfg(google_api_key=SecretStr("g"), openai_api_key=SecretStr("o")))
    assert ex.fallback.model == "gpt-5-nano"


def test_without_an_openai_key_the_agent_is_gemini_only_and_without_keys_it_has_no_model():
    only = agent_llm("executor", cfg(google_api_key=SecretStr("g")))
    assert isinstance(only, GeminiStructured)
    openai_only = agent_llm("executor", cfg(openai_api_key=SecretStr("o")))
    assert isinstance(openai_only, OpenAIStructured)
    assert agent_llm("executor", cfg()) is None


def test_openai_structured_uses_the_responses_api():
    # gpt-6-luna calls functions over Chat Completions only with reasoning off: Responses supports both.
    llm = build_llm(ModelChoice(provider="openai", model="gpt-6-luna"), cfg(openai_api_key=SecretStr("o")))
    assert llm._chat.use_responses_api is True
