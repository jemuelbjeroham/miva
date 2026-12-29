"""MIVA activity: the shared feed is capped, but each incident keeps its own story (the console's "earlier steps"),
in memory and in Redis."""

from datetime import UTC, datetime

import fakeredis
import pytest
from miva_backend.activity.feed import Activity, MemoryActivityLog, RedisActivityLog


@pytest.fixture(params=["memory", "redis"])
def log_(request):
    if request.param == "memory":
        return MemoryActivityLog(keep=5, per_incident=50)
    return RedisActivityLog(fakeredis.FakeAsyncRedis(decode_responses=True), prefix="t", keep=5, per_incident=50)


async def test_an_incident_keeps_all_its_steps_when_others_fill_the_shared_feed(log_):
    feed = Activity(log_)
    for i in range(12):
        await feed.note("INC-a", "executor_agent", f"step {i}")
    for i in range(8):
        await feed.note("INC-b", "miva_system", f"other {i}")
    shared = await log_.recent(100)
    mine = await log_.recent(100, "INC-a")
    assert len(shared) == 5 and all(x.incident_id == "INC-b" for x in shared)
    assert [x.summary for x in mine] == [f"step {i}" for i in reversed(range(12))]  # newest first, none lost
    assert (await log_.recent(3, "INC-a"))[0].summary == "step 11" and len(await log_.recent(3, "INC-a")) == 3
    assert await log_.recent(10, "INC-none") == []
    assert all(x.ts <= datetime.now(UTC) for x in mine)


def test_the_backend_uses_redis_for_the_feed_behind_the_durable_store():
    """The durable store wraps the Redis one: the feed must still go to Redis (shared, survives a restart)."""
    from miva_backend.application import BackendApp
    from miva_backend.graphstore.durable import DurableStateStore
    from miva_backend.state.redis_store import RedisStateStore
    from miva_config import Settings

    inner = RedisStateStore(fakeredis.FakeAsyncRedis(decode_responses=True), prefix="t")
    app = BackendApp.__new__(BackendApp)
    app.cfg, app.activity_override = Settings(_env_file=None), None
    app.store = DurableStateStore(inner, history=None, retry_s=1.0)  # type: ignore[arg-type]
    assert isinstance(app._activity_log(), RedisActivityLog)
