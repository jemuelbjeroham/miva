"""Gemini wrapper: pacing per model, one retry on a rate limit, thinking 0 -> the model's minimum."""

import asyncio
import time

from miva_backend.agents.llm import _Pacer, retry_after


def test_retry_after_reads_googles_delay_and_ignores_other_errors():
    e = RuntimeError("429 RESOURCE_EXHAUSTED ... Please retry in 31.44s. ...")
    assert retry_after(e) == 31.44
    assert retry_after(RuntimeError("429 RESOURCE_EXHAUSTED no delay given")) == 30.0
    assert retry_after(RuntimeError("400 INVALID_ARGUMENT")) is None


async def test_pacer_spaces_a_burst():
    p = _Pacer(rpm=1200)  # 50 ms apart
    t0 = time.monotonic()
    await asyncio.gather(*(p.wait() for _ in range(4)))
    assert time.monotonic() - t0 >= 0.14
    assert _Pacer(0).gap == 0


def test_thinking_zero_asks_for_the_minimum(monkeypatch):
    import langchain_google_genai
    from miva_backend.agents.llm import GeminiStructured
    from miva_config import Settings
    from pydantic import SecretStr

    seen = {}

    class Fake:
        def __init__(self, **kw):
            seen.update(kw)

    monkeypatch.setattr(langchain_google_genai, "ChatGoogleGenerativeAI", Fake)
    cfg = Settings(_env_file=None, google_api_key=SecretStr("k"))
    GeminiStructured("m", cfg, role="executor")
    assert seen.get("thinking_level") == "minimal" and "thinking_budget" not in seen
    seen.clear()
    GeminiStructured("m", cfg, role="troubleshooting")
    assert seen["thinking_budget"] == 1024
