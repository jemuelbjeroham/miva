"""The Kafka relay: the outbox produced to Kafka in order, from where it left off, without losing a record while
Kafka is away. A fake producer stands in for Kafka. Numbers are fictional."""

from __future__ import annotations

import asyncio
import contextlib
import json
import stat
from datetime import UTC, datetime

from miva_contracts.events import TOPIC_CALL_EVENTS, CloudEvent
from miva_phone.events import KafkaOutbox, KafkaRelay
from miva_phone.testing import FakeProducer

T = TOPIC_CALL_EVENTS


def ev(i: int) -> CloudEvent:
    return CloudEvent(id=f"e-{i}", source="miva-edge", type="com.miva.contacts.synced.v1", subject="contacts",
                      time=datetime(2026, 12, 8, tzinfo=UTC), seq=i, data={"count": i})  # fmt: skip


async def fill(outbox: KafkaOutbox, a: int, b: int) -> None:
    for i in range(a, b):
        await outbox.append(T, "contacts", ev(i))


async def no_sleep(_s: float) -> None:
    await asyncio.sleep(0)


def relay(outbox: KafkaOutbox, kafka: FakeProducer, tmp_path, **kw) -> KafkaRelay:
    r = KafkaRelay(outbox, lambda: kafka, [T], tmp_path / "outbox" / "relay.json", idle_s=0.01, sleep=no_sleep, **kw)
    outbox.on_append(r.offer)
    return r


async def until(cond, n: int = 400) -> None:
    for _ in range(n):
        if cond():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("condition not met")


@contextlib.asynccontextmanager
async def running(r: KafkaRelay):
    task = asyncio.create_task(r.run())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def offsets(kafka: FakeProducer) -> list[int]:
    return [rec.offset for rec in kafka.sent]


async def test_catches_up_then_follows_and_resumes_after_a_restart(tmp_path):
    outbox = KafkaOutbox(tmp_path / "outbox")
    await fill(outbox, 0, 3)  # written before the relay started (or while the edge was down)
    kafka = FakeProducer()
    r = relay(outbox, kafka, tmp_path)
    async with running(r):
        await until(lambda: len(kafka.sent) == 3)
        await fill(outbox, 3, 5)  # new records arrive in memory
        await until(lambda: len(kafka.sent) == 5)
    assert offsets(kafka) == [0, 1, 2, 3, 4]
    assert kafka.sent[0].headers["content-type"] == "application/cloudevents+json"
    state = tmp_path / "outbox" / "relay.json"
    assert json.loads(state.read_text()) == {T: 4}
    assert stat.S_IMODE(state.stat().st_mode) == 0o600

    await fill(outbox, 5, 7)  # the edge kept writing while the relay was stopped
    again = FakeProducer()
    async with running(relay(outbox, again, tmp_path)):
        await until(lambda: len(again.sent) == 2)
    assert offsets(again) == [5, 6], "a restart resumes; nothing is sent twice"


async def test_kafka_away_nothing_is_lost_and_order_is_kept(tmp_path):
    outbox = KafkaOutbox(tmp_path / "outbox")
    kafka = FakeProducer()
    kafka.down = True
    r = relay(outbox, kafka, tmp_path)
    async with running(r):
        await fill(outbox, 0, 4)
        await until(lambda: r.status.last_error is not None)
        assert not r.status.connected and kafka.sent == []
        kafka.down = False
        await until(lambda: len(kafka.sent) == 4)
        assert r.status.connected and r.status.last_error is None
    assert offsets(kafka) == [0, 1, 2, 3]


async def test_a_half_sent_batch_is_sent_again_at_least_once(tmp_path):
    outbox = KafkaOutbox(tmp_path / "outbox")
    await fill(outbox, 0, 4)
    kafka = FakeProducer()
    kafka.fail_after = 2
    r = relay(outbox, kafka, tmp_path)
    async with running(r):
        await until(lambda: r.status.positions[T] == 3)
    assert offsets(kafka) == [0, 1, 0, 1, 2, 3], "Kafka may hold a record twice; the listener drops it by id"
    assert kafka.started == 2, "a fresh producer after the failure"


async def test_too_many_waiting_records_are_read_back_from_the_files(tmp_path):
    outbox = KafkaOutbox(tmp_path / "outbox", max_bytes=1500, keep=10)  # small files: the records span rotations
    kafka = FakeProducer()
    kafka.down = True
    r = relay(outbox, kafka, tmp_path, pending_max=3, batch=2)
    async with running(r):
        await fill(outbox, 0, 12)
        assert len(outbox.files(T)) > 1
        kafka.down = False
        await until(lambda: len(kafka.sent) == 12)
    assert offsets(kafka) == list(range(12))


async def test_a_position_past_a_reset_outbox_starts_again(tmp_path):
    (tmp_path / "outbox").mkdir()
    (tmp_path / "outbox" / "relay.json").write_text(json.dumps({T: 99}))
    outbox = KafkaOutbox(tmp_path / "outbox")
    await fill(outbox, 0, 2)
    kafka = FakeProducer()
    async with running(relay(outbox, kafka, tmp_path)):
        await until(lambda: len(kafka.sent) == 2)
    assert offsets(kafka) == [0, 1]


async def test_outbox_offsets_continue_after_a_rotation_and_restart(tmp_path):
    outbox = KafkaOutbox(tmp_path / "outbox", max_bytes=600, keep=5)
    await fill(outbox, 0, 4)
    newest = outbox.last_offset(T)
    outbox.path(T).replace(outbox.path(T).with_suffix(".jsonl.1"))  # the edge stopped just after rotating
    again = KafkaOutbox(tmp_path / "outbox", max_bytes=600, keep=5)
    assert again.last_offset(T) == newest
    rec = await again.append(T, "contacts", ev(9))
    assert rec.offset == newest + 1
    assert [r.offset for r in again.scan(T, newest - 1, 10)] == [newest, newest + 1]
