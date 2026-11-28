import asyncio

import pytest
from miva_voice.core.bus import EventBus, Topic
from miva_voice.core.supervisor import Supervisor

T: Topic[int] = Topic("t")


async def test_each_subscriber_gets_every_item():
    bus = EventBus()
    a, b = bus.subscribe(T), bus.subscribe(T)
    for i in range(3):
        bus.publish(T, i)
    assert [await a.get(1) for _ in range(3)] == [0, 1, 2]
    assert [await b.get(1) for _ in range(3)] == [0, 1, 2]


async def test_slow_subscriber_drops_oldest_and_never_blocks():
    bus = EventBus()
    slow = bus.subscribe(T, maxsize=2)
    for i in range(5):
        bus.publish(T, i)
    assert slow.dropped == 3
    assert [await slow.get(1), await slow.get(1)] == [3, 4]


async def test_close_ends_iteration():
    bus = EventBus()
    sub = bus.subscribe(T)
    bus.publish(T, 1)
    bus.close()
    assert [x async for x in sub] == [1]


async def test_supervisor_restarts_crashing_worker():
    runs = []

    async def flaky():
        runs.append(1)
        if len(runs) < 3:
            raise RuntimeError("boom")

    sup = Supervisor("s", backoff_s=0.001)
    sup.start("flaky", flaky)
    await asyncio.sleep(0.05)
    assert len(runs) == 3 and sup.running == []
    await sup.stop()


async def test_supervisor_stop_cancels_workers():
    async def forever():
        await asyncio.sleep(3600)

    sup = Supervisor("s")
    sup.start("f", forever)
    await asyncio.sleep(0)
    assert sup.running == ["f"]
    await sup.stop()
    assert sup.running == []
    with pytest.raises(ValueError):
        sup.start("f", forever) or sup.start("f", forever)
    await sup.stop()


async def test_subscription_get_nowait():
    from miva_voice.core.bus import EventBus, Topic

    bus = EventBus()
    t: Topic[int] = Topic("t")
    sub = bus.subscribe(t)
    assert sub.get_nowait() is None
    bus.publish(t, 1)
    assert sub.get_nowait() == 1 and sub.get_nowait() is None
