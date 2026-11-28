from fastapi.testclient import TestClient
from miva_contracts import JoinRequest, MeetingStatus
from miva_voice.main import create_app
from miva_voice.meet.join import JoinError


class FakeApp:
    def __init__(self):
        self.joined = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None

    async def join(self, req: JoinRequest):
        if "bad" in req.meet_url:
            raise JoinError("host not allowed")
        self.joined = req

        class S:
            def status(self_inner):
                return MeetingStatus(active=True, session_id="MEET-1", meet_url=req.meet_url)

        return S()

    async def leave(self):
        self.joined = None

    def status(self):
        return MeetingStatus(active=self.joined is not None)


def _client(monkeypatch, token=None):
    from miva_config import Settings

    monkeypatch.setattr("miva_voice.main.settings", lambda: Settings(_env_file=None, meet_bot_token=token))
    return TestClient(create_app(FakeApp))


def test_join_leave_status(monkeypatch):
    with _client(monkeypatch) as c:
        assert c.get("/healthz").json() == {"ok": True}
        r = c.post("/join", json={"meet_url": "https://meet.google.com/abc-defg-hij", "incident_id": "INC-1"})
        assert r.status_code == 200 and r.json()["active"] is True
        assert c.post("/leave").json()["active"] is False


def test_bad_url_is_422(monkeypatch):
    with _client(monkeypatch) as c:
        assert c.post("/join", json={"meet_url": "https://bad.example/x"}).status_code == 422


def test_token_required_when_configured(monkeypatch):
    with _client(monkeypatch, token="s3cret") as c:
        body = {"meet_url": "https://meet.google.com/abc-defg-hij"}
        assert c.post("/join", json=body).status_code == 401
        assert c.post("/join", json=body, headers={"Authorization": "Bearer s3cret"}).status_code == 200


def test_validate_meet_url():
    import pytest
    from miva_voice.meet.join import validate_meet_url
    from miva_voice.meet.selectors import FAKE, MEET

    assert validate_meet_url("https://meet.google.com/abc-defg-hij", MEET)
    for bad in ("http://meet.google.com/abc", "https://evil.example/meet.google.com", "javascript:alert(1)"):
        with pytest.raises(JoinError):
            validate_meet_url(bad, MEET)
    assert validate_meet_url("http://127.0.0.1:9999/fake_meet.html", FAKE)
