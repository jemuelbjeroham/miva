"""The operator wall: the multiviewer feed joined with MIVA's incidents and logs (no simulator: a static feed)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from miva_backend.main import create_app
from miva_backend.multiviewer.feed import FeedState
from miva_backend.testing import event
from miva_contracts import Side
from miva_contracts.console import SourceAlarm, SourceMetrics, SourceState, WallCell, WallLayout

from .conftest import fake_llms

T0 = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)


def src(sid: str, *, ts: datetime = T0, lipsync: float | None = 0.0, alarms: list[SourceAlarm] | None = None):
    ch, side = (sid[:5], sid[-1]) if sid.startswith("CH-") else (None, None)
    return SourceState(
        id=sid,
        channel=ch,
        name="Drama Four",
        side=side,  # type: ignore[arg-type]
        role="playout" if side == "A" else "backup",
        group="Playout A",
        on_air=side == "A",
        status="critical" if alarms else "ok",
        alarms=alarms or [],
        metrics=SourceMetrics(loudness_lufs=-23.0, audio_dbfs=(-12.0, -12.0), lipsync_ms=lipsync),
        stream_url=f"http://sim/live/{sid}/index.m3u8",
        updated_at=ts,
    )


LAYOUT = WallLayout(
    id="main",
    name="Main wall",
    multiviewer_id="MV-1",
    columns=2,
    rows=1,
    cells=[WallCell(source_id="CH-04-A", x=0, y=0), WallCell(source_id="CH-04-B", x=1, y=0)],
)


class Mono:
    t = 100.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def feed() -> FeedState:
    f = FeedState(mono=Mono())
    f.set_layouts([LAYOUT])
    return f


@pytest.fixture
def client(make_backend, feed):
    holder = {}

    def make():
        holder["be"] = make_backend(llms=fake_llms(), multiviewer=feed)
        return holder["be"]

    with TestClient(create_app(make, observability=False)) as c:
        c.backend = holder["be"]
        yield c


def test_feed_keeps_history_and_says_when_the_multiviewer_went_quiet(feed: FeedState):
    assert feed.link().status == "offline"  # nothing heard yet
    for i in range(5):
        feed.update([src("CH-04-A", ts=T0 + timedelta(seconds=i), lipsync=float(i * 10))])
    assert feed.link().status == "live"
    series = {m.metric: m for m in feed.history("CH-04-A")}
    assert [v for _, v in series["lipsync_ms"].points] == [0, 10, 20, 30, 40]
    feed.mono.t += 10  # type: ignore[attr-defined]
    assert feed.link().status == "stale"
    feed.mono.t += 60  # type: ignore[attr-defined]
    assert feed.link().status == "offline"


def test_overview_and_sources_come_from_the_multiviewer(client, feed: FeedState):
    snap = client.get("/operator/overview").json()
    assert snap["layout"]["id"] == "main" and snap["multiviewer"]["status"] == "offline"
    feed.update([src("CH-04-A"), src("CH-04-B")])
    snap = client.get("/operator/overview", params={"layout": "main"}).json()
    assert snap["multiviewer"]["status"] == "live" and snap["layouts"] == [{"id": "main", "name": "Main wall"}]
    srcs = client.get("/operator/sources").json()
    assert [s["id"] for s in srcs] == ["CH-04-A", "CH-04-B"]
    assert srcs[0]["stream_url"] == "http://sim/live/CH-04-A/index.m3u8"


def test_an_empty_multiviewer_is_a_waiting_wall_not_an_error(make_backend):
    empty = FeedState()
    with TestClient(create_app(lambda: make_backend(llms=fake_llms(), multiviewer=empty), observability=False)) as c:
        snap = c.get("/operator/overview").json()
    assert snap["layout"]["cells"] == [] and snap["layouts"] == []


def test_alarms_on_a_channel_with_an_open_incident_carry_its_id(client, feed: FeedState):
    clock = client.backend.clock
    batch = [
        event(clock, "source", level="ERROR", on_air=True, signal="lost", audio_dbfs=-90),
        event(clock, "source", level="ERROR", on_air=True, signal="lost", audio_dbfs=-90),
    ]
    inc = client.post("/ingest/batch", json=[e.model_dump(mode="json") for e in batch]).json()["incidents"][0]
    alarm = SourceAlarm(kind="no_signal", severity="critical", since=T0)
    feed.update([src("CH-04-A", alarms=[alarm]), src("CH-04-B")])
    srcs = {s["id"]: s for s in client.get("/operator/sources").json()}
    assert srcs["CH-04-A"]["alarms"][0]["incident_id"] == inc
    assert srcs["CH-04-B"]["alarms"] == []


def test_source_detail_has_the_pair_history_and_the_channels_log_lines(client, feed: FeedState):
    clock = client.backend.clock
    lines = [
        event(clock, "frame_sync", level="WARN", audio_delay_ms=120),
        event(clock, "encoder", side=Side.B),
        event(clock, "router", side=None),
    ]
    client.post("/ingest/batch", json=[e.model_dump(mode="json") for e in lines])
    feed.update([src("CH-04-A", lipsync=120.0), src("CH-04-B")])
    d = client.get("/operator/sources/CH-04-A").json()
    assert d["pair_id"] == "CH-04-B"
    assert {m["metric"] for m in d["history"]} == {"lipsync_ms", "loudness_lufs"}
    actors = [t["actor"] for t in d["timeline"]]
    assert "frame_sync A" in actors and "router" in actors and "encoder B" not in actors  # its side + sideless
    assert client.get("/operator/sources/NOPE").status_code == 404


def test_the_wall_stream_relays_each_multiviewer_frame(client, feed: FeedState):
    with client.websocket_connect("/operator/sources/stream") as ws:
        client.portal.call(feed.update, [src("CH-04-A", lipsync=80.0)])
        frame = ws.receive_json()
    assert frame["type"] == "sources" and frame["sources"][0]["metrics"]["lipsync_ms"] == 80.0
