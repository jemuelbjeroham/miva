"""HTTP adapters against mocked transports: exact requests out, contracts back, failures as clear errors."""

import json
from datetime import UTC, datetime

import httpx
import pytest
from miva_config import Settings
from miva_contracts import CreateMeetingRequest
from miva_mcp.adapters.google_calendar import CalendarNotConfigured, GoogleCalendarScheduler
from miva_mcp.adapters.tavily import TavilyWebSearch
from miva_mcp.adapters.voice_agent import VoiceAgentMeetingRoom
from miva_mcp.calendar_auth import upsert_env


def _client(handler, **kw):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw)


async def test_tavily_search_request_and_truncated_content():
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.url.path, req.headers["authorization"], json.loads(req.content)))
        return httpx.Response(
            200,
            json={
                "answer": "A",
                "results": [{"title": "T", "url": "u", "content": "c", "raw_content": "x" * 10_000, "score": 0.9}],
            },
        )

    cfg = Settings(_env_file=None, tavily_api_key="tvly-test")
    web = TavilyWebSearch(cfg, client=_client(handler, base_url=cfg.tools.tavily_url))
    plain = await web.search("q", max_results=3, with_content=False)
    full = await web.search("q", max_results=99, with_content=True)
    (p1, auth, b1), (_, _, b2) = seen
    assert p1 == "/search" and auth == "Bearer tvly-test"
    assert b1["include_raw_content"] is False and b1["max_results"] == 3 and b1["include_answer"] is True
    assert b2["include_raw_content"] == "text" and b2["max_results"] == 10, "capped at 10"
    assert plain.results[0].content is None and plain.answer == "A"
    assert len(full.results[0].content) == cfg.tools.web_content_max_chars


def test_tavily_requires_a_key():
    with pytest.raises(RuntimeError, match="TAVILY_API_KEY"):
        TavilyWebSearch(Settings(_env_file=None))


async def test_tavily_bad_key_is_a_clear_error():
    cfg = Settings(_env_file=None, tavily_api_key="bad")
    web = TavilyWebSearch(cfg, client=_client(lambda r: httpx.Response(401), base_url="https://t"))
    with pytest.raises(RuntimeError, match="401"):
        await web.search("q", max_results=1, with_content=False)


def _calendar_cfg(**kw):
    return Settings(
        _env_file=None,
        google_oauth_client_id="cid",
        google_oauth_client_secret="csec",
        google_calendar_refresh_token="rtok",
        **kw,
    )


async def test_calendar_creates_meet_event_and_emails_invites():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        body = json.loads(req.content)
        return httpx.Response(
            200,
            json={
                "id": "ev1",
                "htmlLink": "https://calendar/ev1",
                "hangoutLink": "https://meet.google.com/abc-defg-hij",
                "attendees": body["attendees"],
            },
        )

    cal = GoogleCalendarScheduler(_calendar_cfg(), client=_client(handler))
    start = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    req = CreateMeetingRequest(title="CH07 review", attendees=["a@example.com"], start=start, duration_minutes=45)
    out = await cal.create_meeting(req)
    await cal.create_meeting(req)
    token_calls = [r for r in seen if r.url.host == "oauth2.googleapis.com"]
    event_calls = [r for r in seen if r.url.host == "www.googleapis.com"]
    assert len(token_calls) == 1, "access token is cached until it expires"
    ev = event_calls[0]
    assert ev.url.path == "/calendar/v3/calendars/primary/events"
    assert ev.url.params["sendUpdates"] == "all" and ev.url.params["conferenceDataVersion"] == "1"
    assert ev.headers["authorization"] == "Bearer at"
    body = json.loads(ev.content)
    assert body["conferenceData"]["createRequest"]["conferenceSolutionKey"]["type"] == "hangoutsMeet"
    assert body["end"]["dateTime"].startswith("2026-12-01T15:45")
    assert out.meet_url == "https://meet.google.com/abc-defg-hij" and out.attendees == ["a@example.com"]


async def test_calendar_not_configured_says_how_to_fix():
    cal = GoogleCalendarScheduler(Settings(_env_file=None), client=_client(lambda r: httpx.Response(500)))
    with pytest.raises(CalendarNotConfigured, match="make calendar-auth"):
        await cal.create_meeting(CreateMeetingRequest(title="x"))


async def test_voice_agent_room_sends_contracts_with_bearer():
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path, req.headers.get("authorization"), req.content))
        if req.url.path == "/meet/end":
            return httpx.Response(409, json={"detail": "no active meeting"})
        return httpx.Response(200, json={"ok": True, "posted": "hi"})

    cfg = Settings(_env_file=None, meet_bot_token="bot-tok")
    room = VoiceAgentMeetingRoom(
        cfg, client=_client(handler, base_url="http://va", headers={"Authorization": "Bearer bot-tok"})
    )
    assert (await room.send_chat("hi")).posted == "hi"
    await room.read_chat(7)
    with pytest.raises(RuntimeError, match="not in a meeting"):
        await room.end_meeting()
    assert seen[0][:3] == ("POST", "/meet/chat", "Bearer bot-tok") and json.loads(seen[0][3]) == {"text": "hi"}
    assert seen[1][:2] == ("GET", "/meet/chat")


def test_upsert_env_replaces_or_appends_only_that_key(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# comment\nA=1\nGOOGLE_CALENDAR_REFRESH_TOKEN=old\nB=2\n")
    upsert_env(env, "GOOGLE_CALENDAR_REFRESH_TOKEN", "new")
    assert env.read_text() == "# comment\nA=1\nGOOGLE_CALENDAR_REFRESH_TOKEN=new\nB=2\n"
    upsert_env(env, "C", "3")
    assert env.read_text().endswith("B=2\nC=3\n")
