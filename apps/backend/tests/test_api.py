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
        time.sleep(0.05)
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
