import asyncio
import os
import uuid

import fakeredis
import pytest
from miva_backend.state.redis_store import RedisStateStore
from miva_backend.state.store import MemoryStateStore, SectionOwnershipError, UnknownIncident
from miva_contracts import IncidentStatus, Signal
from miva_contracts.incident import AgentRun, AlertSection, BridgeSection, DetectionSection, SeverityVerdict

REAL_REDIS = os.environ.get("MIVA_TEST_REDIS_URL")  # e.g. redis://localhost:6390/0 (opt-in, real server)


@pytest.fixture(params=["memory", "fakeredis", "redis"])
async def store(request):
    if request.param == "memory":
        s = MemoryStateStore(timeline_max=5)
    elif request.param == "fakeredis":
        s = RedisStateStore(fakeredis.FakeAsyncRedis(decode_responses=True), prefix="t", timeline_max=5)
    else:
        if not REAL_REDIS:
            pytest.skip("set MIVA_TEST_REDIS_URL to also run against a real Redis")
        s = RedisStateStore.from_url(REAL_REDIS, prefix=f"t{uuid.uuid4().hex[:6]}", timeline_max=5)
    yield s
    await s.close()


def _sig(channel="CH-04"):
    return Signal(detector="source_feed_loss", channel=channel, summary=f"{channel} side A: source feed lost")


def _det(sig):
    return DetectionSection(signal=sig, rule_id=sig.detector, evidence_count=1)


async def test_open_find_and_read_back(store):
    sig = _sig()
    st = await store.open_incident(sig, _det(sig))
    assert st.incident_id.startswith("INC-") and st.version == 1 and st.status == IncidentStatus.DETECTED
    assert st.detection.signal.id == sig.id
    assert await store.find_open("source_feed_loss", "CH-04") == st.incident_id
    assert await store.find_open("source_feed_loss", "CH-01") is None
    assert (await store.get(st.incident_id)).timeline[0].event == "signal source_feed_loss"


async def test_each_section_has_one_writer_and_every_write_bumps_the_version(store):
    sig = _sig()
    inc = (await store.open_incident(sig, _det(sig))).incident_id
    v1 = await store.put_section(
        inc, "severity", SeverityVerdict(label="SEV1", source="jev", row="on_air_now"), writer="controller"
    )
    v2 = await store.put_section(inc, "bridge", BridgeSection(status="creating"), writer="meeting_manager")
    assert v2 == v1 + 1
    with pytest.raises(SectionOwnershipError):
        await store.put_section(inc, "bridge", BridgeSection(status="ready"), writer="troubleshooting_agent")
    with pytest.raises(TypeError):
        await store.put_section(inc, "alert", BridgeSection(status="ready"), writer="alert_notifier")
    await store.set_agent(inc, "meeting_manager", AgentRun(status="done"))
    await store.set_status(inc, IncidentStatus.ESCALATED)
    st = await store.get(inc)
    assert st.severity.label == "SEV1" and st.bridge.status == "creating"
    assert st.agents["meeting_manager"].status == "done" and st.status == IncidentStatus.ESCALATED
    assert st.version == v2 + 2


async def test_timeline_is_capped_newest_last(store):
    sig = _sig()
    inc = (await store.open_incident(sig, _det(sig))).incident_id
    for i in range(8):
        await store.add_timeline(inc, "test", f"e{i}")
    events = [t.event for t in (await store.get(inc)).timeline]
    assert events[-1] == "e7" and len(events) <= 6  # redis MAXLEN is approximate


async def test_changes_are_published(store):
    got = []

    async def follow():
        async for ch in store.changes():
            got.append((ch.section, ch.version))
            if ch.section == "alert":
                return

    task = asyncio.create_task(follow())
    await asyncio.sleep(0.05)
    sig = _sig()
    inc = (await store.open_incident(sig, _det(sig))).incident_id
    await store.put_section(inc, "alert", AlertSection(level="critical", sound=True), writer="alert_notifier")
    await asyncio.wait_for(task, 2)
    assert got == [("opened", 1), ("alert", 2)]


async def test_unknown_incident_and_listing(store):
    with pytest.raises(UnknownIncident):
        await store.add_timeline("INC-nope", "x", "y")
    assert await store.get("INC-nope") is None
    for ch in ("CH-01", "CH-02"):
        s = _sig(ch)
        await store.open_incident(s, _det(s))
    assert [s.channel for s in await store.list_recent()] == ["CH-02", "CH-01"]


async def test_learning_sections_round_trip(store):
    from miva_contracts.incident import ClosureSection, IncidentSummary, SummarySection

    sig = _sig()
    inc = (await store.open_incident(sig, _det(sig))).incident_id
    draft = IncidentSummary(headline="h", what_happened="w", impact="i", follow_ups=["f"])
    section = SummarySection(status="pending_review", source="model", draft=draft)
    await store.put_section(inc, "meeting_summary", section, writer="summarizer")
    await store.put_section(inc, "closure", ClosureSection(closed_by="console:x", learned=True), writer="controller")
    with pytest.raises(SectionOwnershipError):
        await store.put_section(inc, "closure", ClosureSection(closed_by="x"), writer="summarizer")
    st = await store.get(inc)
    assert st.meeting_summary.draft == draft and st.closure.learned and st.summary.endswith("source feed lost")
