import time

import pytest
from fastapi.testclient import TestClient
from miva_backend.detector.rule_editor import RuleDraft
from miva_backend.main import create_app
from miva_backend.testing import FakeLLM, event
from miva_contracts import Side
from miva_contracts.incident import RuleSet

from .conftest import fake_llms


@pytest.fixture
def client(make_backend):
    holder = {}

    def make():
        holder["be"] = make_backend(llms=fake_llms() | {"rule_editor": FakeLLM()})
        return holder["be"]

    with TestClient(create_app(make, observability=False)) as c:
        c.backend = holder["be"]
        yield c


def wait_for(client, inc, pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = client.get(f"/incidents/{inc}/state").json()
        if pred(st):
            return st
        time.sleep(0.02)
    raise AssertionError(f"timed out; last state: {st}")


def test_healthz(client):
    assert client.get("/healthz").json() == {"ok": True}


def loss_batch(clock):
    return [
        e.model_dump(mode="json")
        for e in (
            event(clock, "source", side=Side.B, on_air=False, signal="ok"),
            event(clock, "source", level="ERROR", on_air=True, signal="lost", audio_dbfs=-90),
            event(clock, "source", level="ERROR", on_air=True, signal="lost", audio_dbfs=-90),
        )
    ]


def test_ingest_opens_an_incident_and_the_state_fills_in(client):
    res = client.post("/ingest/batch", json=loss_batch(client.backend.clock)).json()
    assert len(res["incidents"]) == 1 and res["merged"] == []
    inc = res["incidents"][0]
    st = wait_for(client, inc, lambda s: s["troubleshooting"] and s["troubleshooting"]["status"] == "ready")
    assert st["severity"]["label"] == "SEV1" and st["bridge"]["status"] == "ready"
    assert client.get(f"/incidents/{inc}/state", params={"since": st["version"]}).status_code == 204
    assert [s["incident_id"] for s in client.get("/incidents").json()] == [inc]
    assert client.get("/incidents/INC-nope").status_code == 404


def test_single_event_ingest_and_quiet_traffic(client):
    e = event(client.backend.clock, "source", signal="ok").model_dump(mode="json")
    assert client.post("/ingest", json=e).json() == {"incidents": [], "merged": []}


def test_alert_ack_records_the_transport_identity(client):
    inc = client.post("/ingest/batch", json=loss_batch(client.backend.clock)).json()["incidents"][0]
    wait_for(client, inc, lambda s: s["alert"] is not None)
    ack = client.post(f"/sre/alerts/{inc}/ack").json()
    assert ack["acknowledged_by"] == "console:unverified" and ack["acknowledged_at"]
    assert client.post("/sre/alerts/INC-nope/ack").status_code == 404


def test_events_socket_streams_the_alert(client):
    with client.websocket_connect("/events") as ws:
        # The server subscribes to the bus after accepting: wait for it, or the alert can go out before (flaky hang).
        for _ in range(200):
            if client.backend.bus.subscribers:
                break
            time.sleep(0.01)
        assert client.backend.bus.subscribers
        client.post("/ingest/batch", json=loss_batch(client.backend.clock))
        for _ in range(50):
            frame = ws.receive_json()
            if frame["type"] == "alert":
                break
    assert frame["level"] == "critical" and frame["sound"] is True and frame["severity"] == "SEV1"


def test_rules_and_proposals(client):
    rules = RuleSet.model_validate(client.get("/detector/rules").json())
    assert rules.version == 1
    # failing model -> 502; no model -> 503; working model -> a pending proposal (never applied by this route)
    assert client.post("/detector/rules/proposals", json={"text": "make it stricter"}).status_code == 502  # model fails
    client.backend.rule_editor.llm = None
    assert client.post("/detector/rules/proposals", json={"text": "make it stricter"}).status_code == 503
    asset = next(r for r in rules.rules if r.id == "asset_duration_mismatch")
    client.backend.rule_editor.llm = FakeLLM(
        {RuleDraft: RuleDraft(action="update", rule=asset.model_copy(update={"value": 60}), rationale="r")}
    )
    p = client.post("/detector/rules/proposals", json={"text": "only big gaps"})
    assert p.status_code == 201 and p.json()["status"] == "pending_approval"
    assert [x["id"] for x in client.get("/detector/rules/proposals").json()] == [p.json()["id"]]
    assert client.get("/detector/rules").json()["version"] == 1


def test_learning_loop_over_http(client):
    from miva_backend.testing import transcript

    inc = client.post("/ingest/batch", json=loss_batch(client.backend.clock)).json()["incidents"][0]
    wait_for(client, inc, lambda s: s["troubleshooting"] and s["troubleshooting"]["status"] == "ready")
    unknown = transcript("INC-nope").model_dump(mode="json")
    assert client.post("/meetings/transcript", json=unknown).status_code == 404
    r = client.post("/meetings/transcript", json=transcript(inc).model_dump(mode="json"))
    assert r.status_code == 202 and r.json() == {"summarizing": True}
    wait_for(client, inc, lambda s: s["meeting_summary"] and s["meeting_summary"]["status"] == "pending_review")
    [review] = client.get("/sre/summaries").json()
    assert review["incident_id"] == inc and review["severity"] == "SEV1" and review["utterances"] == 5
    assert client.post(f"/incidents/{inc}/close").status_code == 409  # summary not reviewed yet
    edited = review["draft"] | {"follow_ups": ["Asha: check the patch panel"]}
    r = client.post(f"/sre/summaries/{inc}", json={"summary": edited})
    assert r.status_code == 200 and r.json()["edited"] is True and r.json()["reviewed_by"] == "console:unverified"
    assert client.post(f"/sre/summaries/{inc}", json={"summary": edited}).status_code == 409
    assert client.post(f"/sre/summaries/{inc}", json={"summary": {"headline": ""}}).status_code == 422
    closed = client.post(f"/incidents/{inc}/close", json={"resolution_note": "On B until the patch is checked."})
    assert closed.status_code == 200 and closed.json()["closure"]["learned"] is True
    assert closed.json()["status"] == "closed" and client.post(f"/incidents/{inc}/close").status_code == 409
    assert client.backend.archive.saved[inc].closure.learned
    advice = client.post("/troubleshoot", json={"text": "CH-04 side A source feed lost, black", "channel": "CH-04"})
    assert advice.status_code == 200 and advice.json()["past_incidents"] == [inc]


def test_transcript_post_needs_the_service_token_when_one_is_set(client):
    from miva_backend.testing import transcript
    from pydantic import SecretStr

    client.backend.cfg.meet_bot_token = SecretStr("s3cret")
    body = transcript("INC-nope").model_dump(mode="json")
    assert client.post("/meetings/transcript", json=body).status_code == 401
    ok = client.post("/meetings/transcript", json=body, headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 404  # authorised; the incident just doesn't exist


def test_brief_says_why_the_bridge_exists_without_addresses(client):
    """MIVA on the bridge must be able to tell attendees why the call exists and why they were invited."""
    inc = client.post("/ingest/batch", json=loss_batch(client.backend.clock)).json()["incidents"][0]
    wait_for(client, inc, lambda s: s["bridge"] and s["bridge"]["status"] == "ready")
    b = client.get(f"/incidents/{inc}/brief").json()
    why = b["why_this_call"]
    assert inc in why and "SEV1" in why and "shift leads" in why and "fired on CH-04" in why
    assert b["invited"] and all("(" in p for p in b["invited"])
    assert "@" not in why and not any("@" in p for p in b["invited"])


def test_close_review_routes(client):
    from miva_backend.auth.middleware import permission_for

    inc = client.post("/ingest/batch", json=loss_batch(client.backend.clock)).json()["incidents"][0]
    wait_for(client, inc, lambda s: s["troubleshooting"] and s["troubleshooting"]["status"] == "ready")
    assert client.get("/sre/close-reviews").json() == []
    details = {"headline": "CH-04 feed back", "what_happened": "Feed restored.", "impact": "black on A"}
    body = {"action": "close", "details": details}
    assert client.post(f"/sre/close-reviews/{inc}", json=body).status_code == 409  # MIVA has not asked
    assert client.post("/sre/close-reviews/INC-nope", json=body).status_code == 404
    assert client.post(f"/sre/close-reviews/{inc}", json={"action": "drop", "details": details}).status_code == 422
    r = client.post(f"/incidents/{inc}/close-via-miva", json={"requested_by": "console:sre-1", "note": "feed fixed"})
    assert r.status_code == 200 and r.json()["action"] == "close" and r.json()["status"] == "closed"
    st = client.get(f"/incidents/{inc}/state").json()
    assert st["closure"]["closed_by"] == "console:sre-1 via MIVA" and st["closure"]["resolution_note"] == "feed fixed"
    assert client.post(f"/incidents/{inc}/close-via-miva", json={"requested_by": "x"}).status_code == 409
    assert permission_for("GET", "/sre/close-reviews") == "sre.view"
    assert permission_for("POST", "/sre/close-reviews/INC-1") == "incidents.close"
    assert permission_for("POST", "/incidents/INC-1/close-via-miva") == "*"  # the services' token only
