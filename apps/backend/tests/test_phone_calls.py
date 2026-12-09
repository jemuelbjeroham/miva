"""The caller agent's calls on the SRE console: miva-wss's frames stored and streamed, the owner's Take / Busy passed
to miva-wss as the signed-in user, and who may do what."""

from datetime import UTC, datetime

import fakeredis
import httpx
import pytest
from fastapi.testclient import TestClient
from miva_backend.main import create_app
from miva_backend.phone_calls.owner import OwnerReplies
from miva_backend.phone_calls.store import MemoryPhoneCallStore, RedisPhoneCallStore
from miva_config import Settings
from miva_contracts.call_audio import OwnerReply
from miva_contracts.console import PhoneCallFeed, PhoneCallFrame, PhoneCallView, PhoneTranscriptLine

T0 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)


def view(sid="PCA-1", **kw) -> PhoneCallView:
    return PhoneCallView(session_id=sid, subject="call/c-0123456789ab", direction="incoming", party="Asha Rao",
                         started_at=T0, **kw)  # fmt: skip


def line(turn, text, sid="PCA-1", speaker="caller") -> PhoneTranscriptLine:
    return PhoneTranscriptLine(session_id=sid, turn=turn, speaker=speaker, text=text, at=T0)


@pytest.fixture(params=["memory", "fakeredis"])
def store(request):
    if request.param == "memory":
        return MemoryPhoneCallStore(keep=2)
    return RedisPhoneCallStore(fakeredis.FakeAsyncRedis(decode_responses=True), prefix="t", keep=2)


async def test_the_latest_view_and_every_turn_are_kept_newest_call_first(store):
    await store.put([PhoneCallFrame(type="call", call=view()), PhoneCallFrame(type="line", line=line(0, "Hel"))])
    await store.put(
        [
            PhoneCallFrame(type="line", line=line(0, "Hello, is Jemuel there?")),
            PhoneCallFrame(type="line", line=line(1, "One moment.", speaker="miva")),
            PhoneCallFrame(type="call", call=view(status="waiting_owner", owner_request="Asha wants Jemuel")),
        ]
    )
    await store.put([PhoneCallFrame(type="call", call=view("PCA-2"))])
    feed = await store.feed()
    assert [c.session_id for c in feed.calls] == ["PCA-2", "PCA-1"]
    assert feed.calls[1].status == "waiting_owner"
    assert [(x.turn, x.text) for x in feed.lines] == [(0, "Hello, is Jemuel there?"), (1, "One moment.")]
    await store.put([PhoneCallFrame(type="call", call=view("PCA-3"))])
    assert [c.session_id for c in (await store.feed()).calls] == ["PCA-3", "PCA-2"], "only the last `keep` calls"
    assert await store.get("PCA-1") is None


async def test_owner_replies_go_to_miva_wss_with_the_users_name():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.path, req.content))
        if "PCA-gone" in req.url.path:
            return httpx.Response(404, json={"detail": "no such call"})
        return httpx.Response(200, json={"ok": True, "detail": "take"})

    replies = OwnerReplies(
        Settings(_env_file=None),
        client=httpx.AsyncClient(base_url="http://wss", transport=httpx.MockTransport(handler)),
    )
    assert (await replies.send("PCA-1", OwnerReply(decision="take", by="jemuel"))).ok
    assert seen[0][0] == "/phone/calls/PCA-1/owner-reply" and b'"by":"jemuel"' in seen[0][1]
    gone = await replies.send("PCA-gone", OwnerReply(decision="busy"))
    assert not gone.ok and "ended" in gone.detail


def test_backend_stores_frames_serves_the_feed_and_streams_it(make_backend):
    holder = {}

    def make():
        holder["be"] = make_backend()
        return holder["be"]

    with TestClient(create_app(make, observability=False)) as c:
        frames = [PhoneCallFrame(type="call", call=view()).model_dump(mode="json"),
                  PhoneCallFrame(type="line", line=line(0, "Hello")).model_dump(mode="json")]  # fmt: skip
        assert c.post("/phone/calls/frames", json=frames).json() == {"stored": 2}
        feed = PhoneCallFeed.model_validate(c.get("/phone/calls").json())
        assert feed.calls[0].party == "Asha Rao" and feed.lines[0].text == "Hello"
        with c.websocket_connect("/phone/calls/stream") as ws:
            assert PhoneCallFrame.model_validate_json(ws.receive_text()).type == "call"
            assert PhoneCallFrame.model_validate_json(ws.receive_text()).line.text == "Hello"
            c.post("/phone/calls/frames", json=[PhoneCallFrame(type="line", line=line(0, "Hello there")).model_dump(
                mode="json")])  # fmt: skip
            assert PhoneCallFrame.model_validate_json(ws.receive_text()).line.text == "Hello there"


def test_who_may_see_calls_answer_for_the_owner_and_post_frames():
    from miva_backend.auth.middleware import permission_for

    assert permission_for("GET", "/phone/calls") == "sre.view"
    assert permission_for("GET", "/phone/calls/stream") == "sre.view"
    assert permission_for("POST", "/phone/calls/PCA-1/owner-reply") == "sre.act"
    assert permission_for("POST", "/phone/calls/frames") == "*", "frames: MIVA services (or an admin) only"
