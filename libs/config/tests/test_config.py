import re

from miva_config import Settings
from miva_config.config import REPO_ROOT
from pydantic import SecretStr

SECRET_FIELDS = {
    "google_api_key",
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
    for f in (
        "gemini_live_model",
        "gemini_troubleshooting_model",
        "gemini_meeting_model",
        "gemini_severity_model",
        "gemini_rule_editor_model",
        "gemini_scribe_model",
        "gemini_executor_model",
        "gemini_embedding_model",
    ):
        assert getattr(s, f), f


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
