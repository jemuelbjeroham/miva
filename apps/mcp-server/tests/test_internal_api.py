"""Internal routes must reject callers without the backend's token. Guardrail test: never skip."""

import pytest
from fastapi.testclient import TestClient
from miva_config import Settings
from miva_mcp.main import create_app

TOKEN = "test-token"


@pytest.fixture
def client():
    with TestClient(create_app(Settings(_env_file=None, mcp_internal_token=TOKEN), observability=False)) as c:
        yield c


def test_healthz(client):
    assert client.get("/healthz").json() == {"ok": True}


@pytest.mark.parametrize("auth", [None, "Bearer wrong", TOKEN])
def test_internal_routes_require_token(client, auth):
    headers = {"Authorization": auth} if auth else {}
    assert client.post("/internal/incidents/INC-1/cancel", headers=headers).status_code == 401
    assert client.post("/internal/kill-switch?enabled=true", headers=headers).status_code == 401


def test_internal_routes_disabled_when_no_token_configured():
    with TestClient(create_app(Settings(_env_file=None, mcp_internal_token=None), observability=False)) as c:
        assert c.post("/internal/incidents/INC-1/cancel", headers={"Authorization": "Bearer "}).status_code == 401


def test_unknown_approval_token_rejected(client):
    body = {
        "token": "nope",
        "approved": True,
        "speaker": {"speaker_id": "s1", "display_name": "Asha", "role": "shift_lead"},
    }
    r = client.post("/internal/approvals", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 403


def test_kill_switch_disables_actions(client):
    r = client.post("/internal/kill-switch?enabled=true", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.json() == {"actions_enabled": False}
