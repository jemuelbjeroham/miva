"""miva_phone events: the tracker's rules, the CloudEvents envelope, the Kafka outbox, the live stream, and the
desk's command events. No D-Bus: snapshots and fakes. Numbers are fictional."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from miva_config import Settings
from miva_config.config import PhoneEdgeSettings
from miva_contracts.events import CATALOGUE, DATA_MODELS, CloudEvent, KafkaRecord
from miva_contracts.phone import PhoneCall
from miva_phone.application import PhoneApplication
from miva_phone.contacts import ContactBook
from miva_phone.desk import PhoneDesk
from miva_phone.errors import PhoneError
from miva_phone.events import (
    CallRegistry,
    CallTracker,
    DirectStream,
    EventPublisher,
    EventWatcher,
    Intents,
    KafkaOutbox,
    Snapshot,
)
from miva_phone.main import create_app, sse_frame
from miva_phone.testing import FakeBluetooth, FakePhonebook, FakeProducer, FakeTelephony

ADDR = "00:11:22:33:44:55"
NUM = "+919845001234"


def tracker(name_of=lambda n: "Asha Rao" if n == NUM else None) -> tuple[CallTracker, Intents]:
    ids = iter(f"c-{i}" for i in range(1, 100))
    intents = Intents(clock=lambda: 0.0)
    return CallTracker(intents, CallRegistry(lambda: next(ids)), name_of), intents


def snap(*calls: tuple[str, str, str | None], up: bool = True, transport: str = "idle") -> Snapshot:
    return Snapshot(up, "Test Phone", ADDR, transport if up else None, 1,
                    tuple(PhoneCall(id=i, state=s, number=n) for i, s, n in calls))  # fmt: skip


def names(evs) -> list[str]:
    return [e[0].removesuffix(".v1") for e in evs]


# ---- catalogue ----------------------------------------------------------------------------------------------------
def test_catalogue_routes_every_event_and_types_the_edge_ones():
    assert {s.topic for s in CATALOGUE.values()} == {"miva.call-events", "miva.transcripts", "miva.agent-events"}
    edge = {n for n, s in CATALOGUE.items() if s.source == "miva-edge"}
    assert edge == set(DATA_MODELS), "every edge event has a data model"
    assert not CATALOGUE["call.missed.v1"].direct and CATALOGUE["call.incoming.v1"].direct
    assert CATALOGUE["agent.handoff_requested.v1"].push


# ---- tracker ------------------------------------------------------------------------------------------------------
def test_phone_link_and_audio_transport():
    t, intents = tracker()
    assert names(t.update(snap(up=False), 0)) == [], "down at the first look: nothing happened"
    up = t.update(snap(), 1)
    assert names(up) == ["phone.connected"] and up[0][2] == {"phone": "00:…:55", "name": "Test Phone",
                                                             "codec": "CVSD"}  # fmt: skip
    assert names(t.update(snap(transport="active"), 2)) == ["audio.transport_changed"]
    assert t.update(snap(transport="active"), 3) == [], "no change, no event"
    down = t.update(snap(up=False), 4)
    assert names(down) == ["phone.disconnected"] and down[0][2]["reason"] == "link_lost"
    t.update(snap(), 5)
    intents.mark("disconnect")
    assert t.update(snap(up=False), 6)[0][2]["reason"] == "requested"


def test_incoming_call_answered_by_miva_then_hung_up_by_the_other_side():
    t, intents = tracker()
    t.update(snap(), 0)
    ring = t.update(snap(("call1", "incoming", NUM)), 10)
    assert names(ring) == ["call.incoming"]
    assert ring[0][1] == "c-1" and ring[0][2] == {"call_id": "c-1", "line": "call1", "number": NUM,
                                                  "name": "Asha Rao", "known_contact": True}  # fmt: skip
    intents.mark("answer", "call1")
    active = t.update(snap(("call1", "active", NUM)), 14)
    assert names(active) == ["call.active"] and active[0][2]["answered_by"] == "miva"
    ended = t.update(snap(), 74.5)
    assert names(ended) == ["call.ended"]
    assert ended[0][2] == {"call_id": "c-1", "line": "call1", "reason": "ended", "duration_s": 60.5, "answered": True}


def test_unanswered_incoming_call_is_missed_unless_miva_rejected_it():
    t, intents = tracker()
    t.update(snap(), 0)
    t.update(snap(("call1", "incoming", "+919845009999")), 10)
    out = t.update(snap(), 25)
    assert names(out) == ["call.ended", "call.missed"]
    assert out[1][2]["ring_duration_s"] == 15.0 and out[1][2]["name"] is None and out[0][2]["answered"] is False
    t.update(snap(("call1", "incoming", NUM)), 30)
    intents.mark("hangup", "call1")
    out = t.update(snap(), 32)
    assert names(out) == ["call.ended"] and out[0][2]["reason"] == "rejected_by_miva"
    assert out[0][1] == "c-2", "the phone reused call1; MIVA's call id is new"


def test_outgoing_call_dialled_by_miva_hold_resume_hangup():
    t, intents = tracker()
    t.update(snap(), 0)
    intents.mark("dial", "9845001234")
    out = t.update(snap(("call1", "dialing", NUM)), 1)
    assert names(out) == ["call.dialing"] and out[0][2]["initiated_by"] == "miva"
    assert names(t.update(snap(("call1", "alerting", NUM)), 2)) == ["call.alerting"]
    out = t.update(snap(("call1", "active", NUM)), 5)
    assert names(out) == ["call.active"] and out[0][2]["answered_by"] == "remote"
    assert names(t.update(snap(("call1", "held", NUM)), 8)) == ["call.held"]
    assert names(t.update(snap(("call1", "active", NUM)), 9)) == ["call.resumed"]
    intents.mark("hangup", "call1")
    out = t.update(snap(), 20)
    assert out[0][2]["reason"] == "hung_up_by_miva" and out[0][2]["duration_s"] == 15.0


def test_call_waiting_names_the_active_call_and_a_handset_dial_is_the_phones():
    t, _ = tracker()
    t.update(snap(), 0)
    out = t.update(snap(("call1", "alerting", NUM)), 1)  # dialled on the handset, first seen already ringing
    assert names(out) == ["call.dialing", "call.alerting"] and out[0][2]["initiated_by"] == "phone"
    t.update(snap(("call1", "active", NUM)), 3)
    out = t.update(snap(("call1", "active", NUM), ("call2", "waiting", "+919845002345")), 4)
    assert names(out) == ["call.waiting"] and out[0][2]["active_call_id"] == "c-1"
    assert out[0][2]["known_contact"] is False


# ---- publisher ----------------------------------------------------------------------------------------------------
def publisher(tmp_path, **kw) -> tuple[EventPublisher, DirectStream, KafkaOutbox]:
    direct, outbox = DirectStream(replay=50, queue_size=kw.pop("queue", 8)), KafkaOutbox(tmp_path / "outbox", **kw)
    t0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    ids = iter(f"00000000-0000-4000-8000-{i:012d}" for i in range(1, 1000))
    return EventPublisher(direct, outbox, clock=lambda: t0, new_id=lambda: next(ids)), direct, outbox


async def test_envelope_seq_and_kafka_record(tmp_path):
    pub, direct, outbox = publisher(tmp_path)
    data = {"call_id": "c-1", "line": "call1", "number": NUM, "name": None, "known_contact": False}
    ev = await pub.emit("call.incoming.v1", data, call_id="c-1")
    assert (ev.specversion, ev.source, ev.type, ev.subject, ev.seq) == (
        "1.0", "miva-edge", "com.miva.call.incoming.v1", "call/c-1", 1)  # fmt: skip
    ev2 = await pub.emit("call.active.v1", {"call_id": "c-1", "line": "call1", "answered_by": "miva"}, call_id="c-1")
    other = await pub.emit("contacts.synced.v1", {"count": 3})
    assert (ev2.seq, other.subject, other.seq) == (2, "contacts", 1)
    recs = outbox.read("miva.call-events")
    assert [r.offset for r in recs] == [0, 1, 2] and [r.key for r in recs] == ["c-1", "c-1", "contacts"]
    assert recs[0].headers == {"content-type": "application/cloudevents+json"} and recs[0].value == ev
    line = json.loads(outbox.path("miva.call-events").read_text().splitlines()[0])
    assert line["value"]["type"] == "com.miva.call.incoming.v1" and line["timestamp_ms"] == 1796731200000
    assert [e.type for e in direct.recent][-1] == "com.miva.contacts.synced.v1"


async def test_bad_data_or_unknown_events_are_refused(tmp_path):
    pub, _, _ = publisher(tmp_path)
    with pytest.raises(ValueError):
        await pub.emit("call.teleported.v1", {})
    with pytest.raises(ValueError):  # pydantic: answered_by must be miva / phone / remote
        await pub.emit("call.active.v1", {"call_id": "c-1", "line": "call1", "answered_by": "someone"})


async def test_outbox_offsets_survive_a_restart_and_files_rotate(tmp_path):
    pub, _, _ = publisher(tmp_path, max_bytes=1200, keep=2)
    for i in range(8):
        await pub.emit("contacts.synced.v1", {"count": i})
    again = KafkaOutbox(tmp_path / "outbox", max_bytes=1200, keep=2)
    ev = CloudEvent.model_validate((await pub.emit("contacts.synced.v1", {"count": 99})).model_dump())
    rec = await again.append("miva.call-events", "contacts", ev)
    assert rec.offset == 9, "a new process continues the offsets"
    assert oct(again.path("miva.call-events").stat().st_mode & 0o777) == "0o600", "owner-only"
    rotated = sorted(p.name for p in (tmp_path / "outbox").iterdir())
    assert "miva.call-events.jsonl.1" in rotated and "miva.call-events.jsonl.3" not in rotated


async def test_live_stream_gets_direct_events_only_and_replays_after_an_id(tmp_path):
    pub, direct, _ = publisher(tmp_path)
    first = await pub.emit("phone.connected.v1", {"phone": "00:…:55", "name": "x", "codec": None})
    got: list[str] = []

    async def listen():
        async for ev in direct.subscribe():
            got.append(ev.type)
            if len(got) == 2:
                return

    task = asyncio.create_task(listen())
    await asyncio.sleep(0)
    await pub.emit("contacts.synced.v1", {"count": 1})  # Kafka only: not on the live stream
    await pub.emit("call.alerting.v1", {"call_id": "c-1", "line": "call1"}, call_id="c-1")
    await pub.emit("call.held.v1", {"call_id": "c-1", "line": "call1"}, call_id="c-1")
    await asyncio.wait_for(task, 1)
    assert got == ["com.miva.call.alerting.v1", "com.miva.call.held.v1"]
    assert [e.type for e in direct.replay_after(first.id)] == got
    assert "id: " in sse_frame(first) and sse_frame(first).endswith("\n\n")


async def test_a_slow_live_client_is_cut_off_not_waited_for(tmp_path):
    pub, direct, _ = publisher(tmp_path, queue=2)
    replay, q = direct.open()
    for _ in range(4):
        await pub.emit("call.alerting.v1", {"call_id": "c-1", "line": "call1"}, call_id="c-1")
    assert direct.subscribers == 0 and direct.dropped_subscribers == 1
    assert await q.get() is None, "told to reconnect"


# ---- watcher + desk -----------------------------------------------------------------------------------------------
def make(tmp_path):
    tel = FakeTelephony()
    bt = FakeBluetooth(telephony=tel)
    pub, direct, outbox = publisher(tmp_path)
    intents, registry = Intents(), CallRegistry()
    book = ContactBook(tmp_path / "contacts.json")
    pe = PhoneEdgeSettings(data_dir=tmp_path, connect_wait_s=0.0, action_settle_s=0.0, dial_min_interval_s=0.0)
    desk = PhoneDesk(tel, bt, FakePhonebook(), book, pe, events=pub, intents=intents, registry=registry)
    watcher = EventWatcher(tel, bt, CallTracker(intents, registry, book.name_of), pub)
    return desk, watcher, tel, direct


async def test_a_call_miva_dials_and_hangs_up_produces_the_lifecycle(tmp_path):
    desk, watcher, tel, direct = make(tmp_path)
    await watcher.step()
    await desk.dial_number(NUM)
    await watcher.step()
    tel._set("call1", state="active")
    await watcher.step()
    await desk.send_tones("1#")
    await desk.hang_up()
    await watcher.step()
    evs = [(e.type.removeprefix("com.miva.").removesuffix(".v1"), e.data) for e in direct.recent]
    assert [n for n, _ in evs] == ["phone.connected", "call.dialing", "call.active", "call.dtmf_sent", "call.ended"]
    assert evs[1][1]["initiated_by"] == "miva" and evs[4][1]["reason"] == "hung_up_by_miva"
    cid = evs[1][1]["call_id"]
    assert all(d.get("call_id") == cid for _, d in evs[1:]) and evs[3][1]["digits"] == "1#"


async def test_failed_commands_and_syncs_are_events(tmp_path):
    desk, _, _, direct = make(tmp_path)
    with pytest.raises(PhoneError):
        await desk.dial_number("+15550100")
    with pytest.raises(PhoneError):
        await desk.answer_call()
    await desk.refresh_contacts()
    await desk.missed_calls()
    await desk.last_called()
    evs = [(e.type.removeprefix("com.miva."), e.data, e.subject) for e in direct.recent]
    assert [e[0] for e in evs] == ["command.failed.v1", "command.failed.v1", "contacts.synced.v1",
                                   "history.synced.v1", "history.synced.v1"]  # fmt: skip
    failed = evs[0][1]
    assert (failed["command"], failed["call_id"], failed["status"]) == ("dial_number", None, 422)
    assert failed["error"].startswith("only Indian numbers")
    assert evs[0][2] == "command" and evs[1][1]["command"] == "answer_call"
    assert evs[2][1] == {"count": 5} and evs[3][1]["types"] == ["missed"] and evs[4][1]["types"] == ["dialed"]


def test_events_routes(tmp_path):
    pe = PhoneEdgeSettings(data_dir=tmp_path, connect_wait_s=0.0, action_settle_s=0.0, events_poll_s=0.05)
    cfg = Settings(phone_edge_token="t", phone_edge=pe)
    tel = FakeTelephony()
    kafka = FakeProducer()

    def factory() -> PhoneApplication:
        return PhoneApplication(cfg, telephony=tel, bluetooth=FakeBluetooth(telephony=tel), phonebook=FakePhonebook(),
                                observability=False, producer=lambda: kafka)  # fmt: skip

    auth = {"Authorization": "Bearer t"}
    with TestClient(create_app(factory)) as c:
        assert c.get("/events/recent").status_code == 401
        c.post("/contacts/refresh", headers=auth)
        for _ in range(50):  # the watcher publishes phone.connected on its first look
            recent = c.get("/events/recent", headers=auth).json()
            if any(e["type"] == "com.miva.phone.connected.v1" for e in recent):
                break
        types = [e["type"] for e in recent]
        assert "com.miva.phone.connected.v1" in types and "com.miva.contacts.synced.v1" in types
        only = c.get("/events/recent?type=contacts.", headers=auth).json()
        assert [e["type"] for e in only] == ["com.miva.contacts.synced.v1"]
        rec = KafkaRecord.model_validate_json(
            (tmp_path / "outbox" / "miva.call-events.jsonl").read_text().split("\n")[0]
        )
        assert rec.topic == "miva.call-events"
        assert c.get("/events/relay").status_code == 401
        for _ in range(50):  # the relay produces what the outbox holds
            relay = c.get("/events/relay", headers=auth).json()
            if relay["lag"] == 0 and relay["sent"] >= 2:
                break
            time.sleep(0.02)
        assert relay["enabled"] and relay["connected"] and relay["lag"] == 0
        assert {"com.miva.phone.connected.v1", "com.miva.contacts.synced.v1"} <= {r.value.type for r in kafka.sent}
