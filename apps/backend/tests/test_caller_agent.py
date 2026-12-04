"""Caller agent (backend side): an incident that pages (SEV1 / SEV2) phones the owning team's on-call ladder through
MCP `phone_call`; code picks the people, never a model, and numbers never appear here."""

from __future__ import annotations

from fastapi.testclient import TestClient
from miva_backend.agents.caller_agent import CallerAgent
from miva_backend.main import create_app
from miva_backend.operator.oncall import OnCallRoster
from miva_backend.state.store import MemoryStateStore
from miva_backend.testing import FakeTools, meeting_ok, phone_ok
from miva_contracts import ActionResult, FaultDomain, Severity, Side, Signal, Team

from .test_agents import CFG, POLICY, incident

ROSTER = OnCallRoster.load(CFG.policy_dir)


def agent(store, tools) -> CallerAgent:
    return CallerAgent(store, tools, POLICY, ROSTER)


def test_the_ladder_is_the_teams_primary_then_secondary():
    assert ROSTER.ladder(Team.VIDEO_ENGINEERING) == ["ravi@example.com", "asha@example.com"]
    assert OnCallRoster({Team.PLAYOUT_SRE: "a@x.io"}, {Team.PLAYOUT_SRE: "a@x.io"}).ladder(Team.PLAYOUT_SRE) == [
        "a@x.io"
    ]


async def test_an_on_air_incident_phones_the_owning_teams_ladder():
    store, tools = MemoryStateStore(), FakeTools({"phone_call": phone_ok(detail="calling Ravi")})
    inc = await incident(store, domain=FaultDomain.SOURCE)
    out = await agent(store, tools).run(inc)
    tool, iid, args = tools.calls[0]
    assert (tool, iid, out.status) == ("phone_call", inc, "done")
    assert args["people"] == ["ravi@example.com", "asha@example.com"] and "incident_id" not in args
    assert (args["severity"], args["channel"], args["on_air"], args["team"]) == (
        "SEV1",
        "CH-04",
        True,
        "video_engineering",
    )
    st = await store.get(inc)
    assert any("phoning on-call video_engineering: Ravi Menon, then Asha Rao" in t.event for t in st.timeline)


async def test_a_refused_or_failed_call_is_a_failed_run_on_the_timeline():
    store = MemoryStateStore()
    inc = await incident(store)
    refused = FakeTools({"phone_call": phone_ok(accepted=False, detail="no phone number on file for anyone")})
    out = await agent(store, refused).run(inc)
    assert out.status == "failed" and "no phone number on file" in out.detail
    down = FakeTools({"phone_call": ActionResult(ok=False, tool="phone_call", error="kill switch is on")})
    assert (await agent(store, down).run(inc)).error == "kill switch is on"
    deduped = FakeTools({"phone_call": phone_ok(accepted=False, deduped=True)})
    assert (await agent(store, deduped).run(inc)).status == "done"


def test_policy_pages_sev1_and_sev2_only():
    assert "caller_agent" in POLICY.actions(Severity.SEV1).branches()
    assert "caller_agent" in POLICY.actions(Severity.SEV2).branches()
    assert "caller_agent" not in POLICY.actions(Severity.SEV3).branches()


async def test_a_sev1_incident_runs_the_caller_agent_once(make_backend):
    tools = FakeTools({"meeting_create": meeting_ok(), "phone_call": phone_ok()})
    sig = Signal(detector="source_feed_loss", channel="CH-04", summary="CH-04 source feed lost", side=Side.A,
                 fault_domain=FaultDomain.SOURCE, facts={"on_air": True})  # fmt: skip
    async with make_backend(tools=tools) as be:
        out = await be.controller.on_signal(sig)
        await be.controller.drain()
        be.controller.reassess(out.incident_id, sig)  # new information: re-triaged, but never a second call
        await be.controller.drain()
        st = await be.store.get(out.incident_id)
    assert st.agents["caller_agent"].status == "done"
    assert [c[2]["people"] for c in tools.calls if c[0] == "phone_call"] == [["ravi@example.com", "asha@example.com"]]


def test_call_events_go_on_the_timeline(make_backend):
    with TestClient(create_app(lambda: make_backend(), observability=False)) as c:
        be = c.app.state.backend
        inc = c.portal.call(lambda: incident(be.store))
        call = phone_ok().output["call"] | {"incident_id": inc, "state": "acknowledged"}
        r = c.post("/calls/events", json={"call": call, "message": "Ravi took the incident (pressed 1)"})
        assert r.status_code == 204
        st = c.portal.call(be.store.get, inc)
        last = st.timeline[-1]
        assert (last.actor, last.event) == ("caller_agent", "Ravi took the incident (pressed 1)")
        unknown = call | {"incident_id": "INC-nope"}
        assert c.post("/calls/events", json={"call": unknown, "message": "x"}).status_code == 204
