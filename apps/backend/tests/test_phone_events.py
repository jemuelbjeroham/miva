"""The phone events listener: both lanes into one feed (each event once), gaps in seq, the lanes' status, the
store in memory and in Redis (fakeredis), and the backend's routes. Fake lanes; no edge, no Kafka. Numbers are
fictional."""

from __future__ import annotations

import asyncio
import contextlib
import time
from datetime import UTC, datetime, timedelta

import fakeredis
import httpx
import pytest
from fastapi.testclient import TestClient
from miva_backend.main import create_app
from miva_backend.phone_events import MemoryPhoneEventStore, PhoneListener, RedisPhoneEventStore, SeqTracker
from miva_backend.phone_events.application import ListenerApplication
from miva_backend.phone_events.lanes import DirectLane, KafkaLane, parse_sse
from miva_backend.phone_events.main import create_app as create_listener_app
from miva_contracts.console import PhoneEventFeed, PhoneEventFrame
from miva_contracts.events import CloudEvent

T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def ev(n: int, *, subject: str = "call/c-1", name: str = "call.incoming.v1", seq: int | None = None,
       at: datetime | None = None) -> CloudEvent:  # fmt: skip
    data = {"call_id": "c-1", "line": "call1", "number": "+919845001234", "name": None, "known_contact": False}
    return CloudEvent(id=f"e-{n}", source="miva-edge", type=f"com.miva.{name}", subject=subject,
                      time=at or T0, seq=seq or n, data=data if name.startswith("call.incoming") else {})  # fmt: skip


@pytest.fixture(params=["memory", "fakeredis"])
def store(request):
    if request.param == "memory":
        return MemoryPhoneEventStore(keep=50)
    return RedisPhoneEventStore(fakeredis.FakeAsyncRedis(decode_responses=True), prefix="t", keep=50)


def listener(store, **kw) -> PhoneListener:
    clock = kw.pop("clock", lambda: T0 + timedelta(milliseconds=40))
    return PhoneListener(store, [], clock=clock, **kw)


# ---- one feed, each event once -------------------------------------------------------------------------------------
async def test_the_first_copy_is_recorded_the_second_only_adds_its_lane(store):
    li = listener(store)
    assert await li.handle(ev(1), "direct") is True
    assert await li.handle(ev(1), "kafka") is False  # the same event, a moment later on Kafka
    assert await li.handle(ev(2, name="call.missed.v1"), "kafka") is True  # Kafka-only events come in once
    assert await li.handle(ev(2, name="call.missed.v1"), "kafka") is False  # Kafka redelivered it (at least once)
    items = await store.recent(10)
    assert [i.event.id for i in items] == ["e-2", "e-1"], "newest first"
    assert items[1].lanes == ["direct", "kafka"] and items[0].lanes == ["kafka"]
    assert items[1].latency_ms == 40
    s = li.stats
    assert (s.direct_events, s.kafka_events, s.duplicates) == (1, 1, 2)


async def test_frames_tell_the_console_about_events_and_late_lanes(store):
    li = listener(store)
    frames: list[PhoneEventFrame] = []
    follow = store.follow()

    async def collect():
        async for f in follow:
            frames.append(f)

    task = asyncio.create_task(collect())
    await asyncio.sleep(0.01)
    await li.handle(ev(1), "direct")
    await li.handle(ev(1), "kafka")
    await li.handle(ev(1), "kafka")  # a third copy: no new lane, no frame
    li.lane_status("direct", "live")
    await li.beat()
    for _ in range(100):
        if len(frames) >= 3:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert [f.type for f in frames] == ["event", "lane", "stats"]
    assert frames[1].event_id == "e-1" and frames[1].via == "kafka"
    assert frames[2].stats.direct == "live" and frames[2].stats.duplicates == 2
    assert (await store.stats()).direct == "live"


# ---- gaps -----------------------------------------------------------------------------------------------------------
def test_a_missing_seq_filled_by_the_other_lane_is_not_lost():
    g = SeqTracker(grace_s=30)
    g.observe("call/c-1", 1, T0, now=0)
    g.observe("call/c-1", 3, T0, now=1)  # 2 (call.missed, Kafka-only) not here yet
    assert g.open == 1
    g.observe("call/c-1", 2, T0, now=2)  # Kafka brought it
    assert g.open == 0 and g.sweep(now=100) == 0


def test_a_seq_neither_lane_brings_is_lost_after_the_grace_time():
    g = SeqTracker(grace_s=30)
    g.observe("phone", 1, T0, now=0)
    g.observe("phone", 4, T0, now=1)
    assert g.sweep(now=10) == 0 and g.open == 2
    assert g.sweep(now=31) == 2 and g.open == 0


def test_an_edge_restart_starts_the_numbers_over_but_kafka_history_does_not():
    g = SeqTracker(grace_s=30)
    g.observe("phone", 5, T0, now=0)
    g.observe("phone", 1, T0 - timedelta(hours=1), now=1)  # an old event replayed from Kafka: ignored
    g.observe("phone", 6, T0, now=2)
    assert g.open == 0
    g.observe("phone", 1, T0 + timedelta(minutes=5), now=3)  # the edge restarted
    g.observe("phone", 2, T0 + timedelta(minutes=5), now=4)
    assert g.open == 0


async def test_the_listener_counts_lost_events_in_its_status(store):
    now = {"t": 0.0}
    li = listener(store, monotonic=lambda: now["t"], gap_grace_s=30)
    await li.handle(ev(1, subject="phone", name="phone.connected.v1"), "direct")
    await li.handle(ev(3, subject="phone", name="phone.connected.v1"), "direct")
    assert (await li.beat()).gaps_open == 1
    now["t"] = 100.0
    snap = await li.beat()
    assert snap.gaps_lost == 1 and snap.gaps_open == 0


# ---- lanes ----------------------------------------------------------------------------------------------------------
def test_sse_frames_parse_and_keepalives_are_ignored():
    assert parse_sse([": keepalive"]) == (None, None)
    assert parse_sse(["id: e-1", "event: com.miva.call.incoming.v1", 'data: {"a":1}']) == ("e-1", '{"a":1}')


async def no_sleep(_s: float) -> None:
    await asyncio.sleep(0)


async def test_direct_lane_resumes_with_last_event_id_and_reconnects():
    seen_headers: list[dict] = []
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503)
        body = f": keepalive\n\nid: e-7\nevent: x\ndata: {ev(7).model_dump_json()}\n\n"
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    last = {"id": "e-6"}

    async def get_last():
        return last["id"]

    async def save_last(i):
        last["id"] = i

    lane = DirectLane("http://edge:8050", "tok", last_id=get_last, save_last_id=save_last,
                      transport=httpx.MockTransport(handler), sleep=no_sleep)  # fmt: skip
    got, statuses = [], []

    async def on_event(e):
        got.append(e.id)

    task = asyncio.create_task(lane.run(on_event, statuses.append))
    for _ in range(200):
        if got:
            break
        await asyncio.sleep(0.005)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert got[0] == "e-7" and last["id"] == "e-7"
    assert seen_headers[0]["authorization"] == "Bearer tok" and seen_headers[1]["last-event-id"] == "e-6"
    assert statuses[:4] == ["connecting", "down", "connecting", "live"]


class FakeConsumer:
    def __init__(self, batches: list[list[bytes]], *, fail_start: bool = False) -> None:
        self.batches, self.fail_start, self.commits, self.stopped = batches, fail_start, 0, False

    async def start(self):
        if self.fail_start:
            raise ConnectionError("no broker")

    async def getmany(self, timeout_ms):
        if self.batches:
            return self.batches.pop(0)
        await asyncio.sleep(0.01)
        return []

    async def commit(self):
        self.commits += 1

    async def ping(self):
        return None

    async def stop(self):
        self.stopped = True


async def test_kafka_lane_retries_skips_bad_records_and_commits_after_recording():
    consumers = iter([FakeConsumer([], fail_start=True),
                      FakeConsumer([[b"not json", ev(1).model_dump_json().encode()]])])  # fmt: skip
    made: list[FakeConsumer] = []

    def new():
        made.append(next(consumers))
        return made[-1]

    lane = KafkaLane(new, sleep=no_sleep)
    got, statuses = [], []

    async def on_event(e):
        got.append(e.id)

    task = asyncio.create_task(lane.run(on_event, statuses.append))
    for _ in range(200):
        if got and made[-1].commits:
            break
        await asyncio.sleep(0.005)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert got == ["e-1"] and made[-1].commits == 1
    assert made[0].stopped, "a consumer that failed to start is closed"
    assert statuses[:4] == ["connecting", "down", "connecting", "live"]


# ---- the listener process and the backend's routes -----------------------------------------------------------------
class OneShotLane:
    def __init__(self, name: str, events: list[CloudEvent]) -> None:
        self.name, self.events = name, events

    async def run(self, on_event, on_status):
        on_status("live")
        for e in self.events:
            await on_event(e)
        await asyncio.Event().wait()


def test_listener_process_records_both_lanes_and_reports_health(cfg):
    st = MemoryPhoneEventStore()
    lanes = [OneShotLane("direct", [ev(1)]), OneShotLane("kafka", [ev(1), ev(2, name="call.missed.v1")])]
    app = create_listener_app(lambda: ListenerApplication(cfg, store=st, lanes=lanes), observability=False)
    with TestClient(app) as c:
        for _ in range(100):
            h = c.get("/healthz")
            if h.json()["kafka_events"] + h.json()["direct_events"] == 2:
                break
            time.sleep(0.01)
        body = h.json()
        assert h.status_code == 200 and body["direct"] == "live" and body["kafka"] == "live"
        assert body["duplicates"] == 1


def test_backend_serves_the_feed_and_streams_it(cfg, make_backend):
    holder = {}

    def make():
        holder["be"] = make_backend()
        return holder["be"]

    with TestClient(create_app(make, observability=False)) as c:
        store = holder["be"].phone_events
        li = listener(store)
        c.portal.call(li.handle, ev(1), "direct")
        c.portal.call(li.beat)
        feed = PhoneEventFeed.model_validate(c.get("/phone/events").json())
        assert [i.event.id for i in feed.items] == ["e-1"] and feed.stats is not None
        with c.websocket_connect("/phone/events/stream") as ws:
            first = PhoneEventFrame.model_validate_json(ws.receive_text())
            assert first.type == "event" and first.item.event.id == "e-1"
            assert PhoneEventFrame.model_validate_json(ws.receive_text()).type == "stats"
            c.portal.call(li.handle, ev(1), "kafka")
            late = PhoneEventFrame.model_validate_json(ws.receive_text())
            assert late.type == "lane" and late.via == "kafka"


def test_phone_events_are_for_people_who_may_see_the_sre_console():
    from miva_backend.auth.middleware import permission_for

    assert permission_for("GET", "/phone/events") == "sre.view"
    assert permission_for("GET", "/phone/events/stream") == "sre.view"


async def test_kafka_lane_creates_topics_before_connecting_and_retries_if_it_cannot():
    calls = {"prepare": 0}

    async def prepare():
        calls["prepare"] += 1
        if calls["prepare"] == 1:
            raise ConnectionError("no broker yet")

    consumer = FakeConsumer([[ev(1).model_dump_json().encode()]])
    lane = KafkaLane(lambda: consumer, prepare=prepare, sleep=no_sleep)
    got, statuses = [], []

    async def on_event(e):
        got.append(e.id)

    task = asyncio.create_task(lane.run(on_event, statuses.append))
    for _ in range(200):
        if got:
            break
        await asyncio.sleep(0.005)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert calls["prepare"] == 2 and got == ["e-1"]
    assert statuses[:4] == ["connecting", "down", "connecting", "live"]
