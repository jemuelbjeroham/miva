import asyncio

from miva_backend.graph import AgentNodes, IncidentGraphState, build_graph
from miva_backend.testing import FakeJev, event
from miva_contracts import IncidentStatus, Side

from .conftest import fake_llms


def feed_loss(clock):
    return [
        event(clock, "source", side=Side.B, on_air=False, signal="ok", audio_dbfs=-18),
        event(clock, "source", level="ERROR", on_air=True, signal="lost", audio_dbfs=-90),
        event(clock, "source", level="ERROR", on_air=True, signal="lost", audio_dbfs=-90),
    ]


async def run(backend, events):
    outcomes = []
    for e in events:
        outcomes += await backend.ingest(e)
    await backend.controller.drain()
    return outcomes


async def test_sev1_runs_alert_bridge_and_troubleshooting_in_parallel(make_backend):
    async with make_backend() as be:
        frames = []

        async def collect():
            async for f in be.bus.subscribe():
                frames.append(f)

        t = asyncio.create_task(collect())
        await asyncio.sleep(0)
        out = await run(be, feed_loss(be.clock))
        inc = out[0].incident_id
        st = await be.store.get(inc)
        t.cancel()
    assert [o.merged for o in out] == [False]  # one signal, one incident
    assert st.severity.label == "SEV1" and st.status == IncidentStatus.ESCALATED
    assert st.alert.level == "critical" and st.bridge.status == "ready" and st.bridge.miva_joined
    assert st.troubleshooting.status == "ready"
    assert {k: v.status for k, v in st.agents.items()} == {
        "alert_notifier": "done",
        "meeting_manager": "done",
        "troubleshooting_agent": "done",
        "executor_agent": "done",  # the plan was handed to the executor (no tools faked here: steps are manual)
        "caller_agent": "done",  # SEV1 pages: the on-call ladder is phoned
    }
    assert st.execution.status == "done" and {r.status for r in st.execution.steps} == {"manual"}
    assert [f.type for f in frames if f.type == "alert"] == ["alert"]
    assert inc in be.archive.saved  # finalize archived it (the Neo4j history in deployment)
    events = [x.event for x in st.timeline]
    assert events[0] == "signal source_feed_loss" and any(
        e.startswith("severity SEV1 (jev, on_air_now)") for e in events
    )


async def test_repeat_signals_merge_into_the_open_incident(make_backend):
    async with make_backend() as be:
        first = await run(be, feed_loss(be.clock))
        be.clock.advance(400)  # past the detector cooldown: the rule fires again
        again = await run(be, feed_loss(be.clock)[1:])
        st = await be.store.get(first[0].incident_id)
        assert len(await be.store.list_recent()) == 1
    assert again[0].merged and again[0].incident_id == first[0].incident_id
    assert st.detection.evidence_count == 2


async def test_sev3_only_troubleshoots(make_backend):
    async with make_backend(jev=FakeJev({"redundancy_lost": 0.9})) as be:
        out = await run(be, [event(be.clock, "playout", side=Side.B, on_air=False, duration_delta_s=1080)])
        st = await be.store.get(out[0].incident_id)
        tools = be.meeting.tools
    assert st.severity.label == "SEV3" and st.status == IncidentStatus.TRIAGED
    assert st.alert is None and st.bridge is None and st.troubleshooting.status == "ready"
    assert tools.calls == []


async def test_a_failing_or_slow_agent_does_not_stop_the_others(make_backend, cfg):
    class Boom:
        async def call(self, *a):
            raise RuntimeError("mcp exploded")

    class SlowLLM:
        async def generate(self, *a):
            await asyncio.sleep(5)

    llms = fake_llms() | {"troubleshooting": SlowLLM()}
    cfg.agents.troubleshooting_timeout_s = 0.2
    async with make_backend(tools=Boom(), llms=llms) as be:
        out = await run(be, feed_loss(be.clock))
        st = await be.store.get(out[0].incident_id)
    runs = {k: v.status for k, v in st.agents.items()}
    assert runs == {
        "alert_notifier": "done",
        "meeting_manager": "failed",
        "troubleshooting_agent": "timed_out",
        "caller_agent": "failed",  # its tool failed too; the others carried on
    }
    assert "mcp exploded" in st.agents["meeting_manager"].error
    assert st.alert.level == "critical"  # the alert still went out


async def test_no_jev_no_gemini_falls_back_to_the_rule_floor(make_backend):
    async with make_backend(jev=None, llms={}) as be:
        out = await run(be, feed_loss(be.clock))
        st = await be.store.get(out[0].incident_id)
    assert (st.severity.label, st.severity.source, st.severity.needs_review) == ("SEV2", "rule_floor", True)
    assert st.alert.level == "warning" and st.alert.sound is False
    assert st.bridge is None and st.troubleshooting.status == "findings"  # SEV2: no bridge unless a person asks


async def test_sev2_opens_a_bridge_only_when_a_person_asks(make_backend):
    from miva_contracts.operator import BridgeRequest

    async with make_backend(jev=None, llms={}) as be:
        out = await run(be, feed_loss(be.clock))
        inc = out[0].incident_id
        st = await be.store.get(inc)
        assert st.severity.label == "SEV2" and st.bridge is None and "meeting_manager" not in st.agents
        assert [c[0] for c in be.meeting.tools.calls].count("phone_call") == 1  # SEV2 still pages
        made = await be.operator_desk.open_bridge(BridgeRequest(channel="CH-04", requested_by="sre"))
        st = await be.store.get(inc)
    assert made.status == "ready" and made.incident_id == inc and st.bridge.status == "ready"
    assert [c[0] for c in be.meeting.tools.calls].count("meeting_create") == 1


# ------------------------------------------------------------------ graph shape
async def test_graph_fans_out_to_the_chosen_branches_then_finalizes_once():
    calls = []

    def node(name, update=None):
        async def n(_s):
            calls.append(name)
            return {**(update or {}), "trail": [name]}

        return n

    nodes = AgentNodes(
        classify=node("classify", {"branches": ["alert", "troubleshooting_agent"]}),
        alert=node("alert"),
        meeting_manager=node("meeting_manager"),
        troubleshooting_agent=node("troubleshooting_agent"),
        finalize=node("finalize"),
    )
    from miva_contracts import Signal

    out = await build_graph(nodes).ainvoke(
        IncidentGraphState(incident_id="INC-1", signal=Signal(detector="d", summary="s"))
    )
    assert out["trail"][:2] == ["classify", "route"] and out["trail"][-1] == "finalize"
    assert sorted(out["trail"][2:-1]) == ["alert", "troubleshooting_agent"] and calls.count("finalize") == 1


async def test_graph_with_nothing_to_start_goes_straight_to_finalize():
    from miva_contracts import Signal

    out = await build_graph().ainvoke(IncidentGraphState(incident_id="INC-1", signal=Signal(detector="d", summary="s")))
    assert out["trail"] == ["classify", "route", "finalize"]


async def test_one_fault_many_rules_is_one_incident(make_backend):
    # Found in the live run: feed loss also tripped audio_silence and error_burst -> 3 incidents for one fault.
    async with make_backend() as be:
        c = be.clock
        evs = feed_loss(c)
        for _ in range(8):
            c.advance(1)
            evs.append(event(c, "source", level="ERROR", on_air=True, signal="lost", audio_dbfs=-90))
        out = await run(be, evs)
        incidents = await be.store.list_recent()
        st = incidents[0]
    assert len(incidents) == 1 and {o.incident_id for o in out} == {st.incident_id}
    assert set(st.detection.related_rules) == {"audio_silence", "error_burst"}
    assert any(t.event.startswith("related signal audio_silence") for t in st.timeline)


async def test_a_worse_related_signal_re_triages_and_starts_only_missing_agents(make_backend):
    async with make_backend(jev=None, llms={}) as be:
        c = be.clock
        first = await run(be, [event(c, "playout", side=Side.B, on_air=False, duration_delta_s=1080)])
        inc = first[0].incident_id
        before = await be.store.get(inc)
        # no model and no T1: findings only, so the executor never starts
        assert before.severity.label == "SEV3" and set(before.agents) == {"troubleshooting_agent"}
        c.advance(5)
        await run(be, feed_loss(c))  # SEV2 floor on the same channel
        st = await be.store.get(inc)
        tools = be.meeting.tools
    assert st.severity.label == "SEV2" and st.alert.level == "warning" and st.bridge is None
    assert [c[0] for c in tools.calls].count("meeting_create") == 0  # SEV2: a bridge only when a person asks
    assert [c[0] for c in tools.calls].count("phone_call") == 1  # SEV2 now pages: one call
    assert st.agents["troubleshooting_agent"].started_at == before.agents["troubleshooting_agent"].started_at


async def test_bridge_that_could_not_be_created_marks_the_agent_failed(make_backend):
    from miva_backend.testing import FakeTools
    from miva_contracts import ActionResult

    down = FakeTools({"meeting_create": ActionResult(ok=False, tool="meeting_create", error="MCP unreachable")})
    async with make_backend(tools=down) as be:
        out = await run(be, feed_loss(be.clock))
        st = await be.store.get(out[0].incident_id)
    assert st.agents["meeting_manager"].status == "failed" and st.agents["meeting_manager"].error == "MCP unreachable"
