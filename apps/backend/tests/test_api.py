from fastapi.testclient import TestClient
from miva_backend.main import app

client = TestClient(app)  # no `with`: lifespan (file logging) not started in unit tests


def test_healthz():
    assert client.get("/healthz").json() == {"ok": True}


def test_ingest_opens_incident_on_signal():
    event = {
        "system": "playout",
        "channel": "CH07",
        "side": "B",
        "message": "asset closed",
        "attrs": {"duration_delta_s": 1080},
    }
    ids = client.post("/ingest", json=event).json()["incidents"]
    assert len(ids) == 1
    assert client.get(f"/incidents/{ids[0]}").json()["channel"] == "CH07"


def test_unknown_incident_404():
    assert client.get("/incidents/INC-nope").status_code == 404
