import re

from miva_config import Settings
from miva_config.config import REPO_ROOT
from pydantic import SecretStr

SECRET_FIELDS = {
    "google_api_key",
    "openai_api_key",
    "twilio_account_sid",
    "twilio_auth_token",
    "phone_edge_token",
    "phone_audio_token",
    "typesafe_api_key",
    "mcp_internal_token",
    "google_chat_webhook_url",
    "meet_bot_google_account",
    "langfuse_public_key",
    "langfuse_secret_key",
    "meet_bot_token",
    "tavily_api_key",
    "google_oauth_client_id",
    "google_oauth_client_secret",
    "google_calendar_refresh_token",
    "auth_secret",
    "sso_client_secret",
}


def test_env_example_holds_only_secrets():
    keys = set(re.findall(r"^([A-Z_]+)=", (REPO_ROOT / ".env.example").read_text(), flags=re.M))
    assert {k.lower() for k in keys} == SECRET_FIELDS


def test_secret_values_are_masked():
    s = Settings(_env_file=None, typesafe_api_key="abc", mcp_internal_token="xyz")
    assert isinstance(s.typesafe_api_key, SecretStr) and "abc" not in repr(s) and "xyz" not in str(s)


def test_models_are_configured():
    s = Settings(_env_file=None)
    for f in ("gemini_live_model", "gemini_embedding_model", "gemini_screen_model", "gemini_transcribe_model"):
        assert getattr(s, f), f
    for role in ("severity", "meeting", "executor", "summarizer", "rule_editor", "compaction", "scribe"):
        m = s.models.for_role(role)
        assert m.primary.provider == "gemini" and m.primary.model, role  # Gemini first (CLAUDE.md rule 1)
        assert m.fallback is not None and m.fallback.provider == "openai", role


def test_fallbacks_nano_for_the_gemini_agents():
    s = Settings(_env_file=None).models
    assert {s.for_role(r).fallback.model for r in ("executor", "severity", "meeting")} == {"gpt-5-nano"}


def test_console_chat_and_troubleshooting_are_openai_first_with_a_gemini_fallback():
    s = Settings(_env_file=None)
    for role in ("chat", "troubleshooting"):
        m = s.models.for_role(role)
        assert (m.primary.provider, m.primary.model) == ("openai", "gpt-6-luna"), role
        assert m.fallback is not None and m.fallback.provider == "gemini", role
    assert s.chat.openai_reasoning_effort == "none"  # GPT-6 calls tools over chat completions only without reasoning


def test_an_agent_model_is_changed_from_the_environment(monkeypatch):
    monkeypatch.setenv("MODELS__EXECUTOR__PRIMARY__PROVIDER", "openai")
    monkeypatch.setenv("MODELS__EXECUTOR__PRIMARY__MODEL", "gpt-5-nano")
    ex = Settings(_env_file=None).models.executor
    assert (ex.primary.provider, ex.primary.model) == ("openai", "gpt-5-nano")


def test_unknown_agent_is_an_error():
    import pytest

    with pytest.raises(KeyError):
        Settings(_env_file=None).models.for_role("nobody")


def test_env_var_overrides_config(monkeypatch):
    monkeypatch.setenv("MCP_URL", "http://mcp-server:8080")
    assert Settings(_env_file=None).mcp_url == "http://mcp-server:8080"


def test_blank_secret_is_unset():
    assert Settings(_env_file=None, typesafe_api_key="").typesafe_api_key is None


def test_nested_override(monkeypatch):
    monkeypatch.setenv("MEET__HEADLESS", "true")
    monkeypatch.setenv("LOGGING__LEVEL", "DEBUG")
    s = Settings(_env_file=None)
    assert s.meet.headless is True and s.logging.level == "DEBUG"
