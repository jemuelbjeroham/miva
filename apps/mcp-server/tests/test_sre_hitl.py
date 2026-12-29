"""SRE console agent: maximum tool access, and a person approves every action on the console (HITL).
Guardrail tests: never skip or weaken them."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import Client
from miva_config import Settings
from miva_contracts import Approval, Speaker, SpeakerTrust
from miva_mcp import bindings as t
from miva_mcp.adapters.pager import SimulatedPager
from miva_mcp.adapters.simulator import SimulatorEstate
from miva_mcp.adapters.ticketing import SimulatedTicketing
from miva_mcp.bindings import MivaAdapters
from miva_mcp.guardrails.approvals import ApprovalError
from miva_mcp.main import create_app


class FakePods:
    def __init__(self):
        self.restarts = []

    async def pod_status(self, channel, system):
        return {"pods": [{"pod": "source-ch-04-a", "status": "degraded"}]}

    async def restart_pod(self, channel, system):
        self.restarts.append((channel, system))
        return {"restarted": True, "cleared_faults": ["source_feed_loss"]}


class FakeTroubleshooter:
    async def troubleshoot(self, text, channel):
        from miva_contracts.incident import TroubleshootAdvice

        return TroubleshootAdvice(plan=None, source="none")


SRE = Speaker(speaker_id="console:sre", display_name="SRE console", role="playout_sre", trust=SpeakerTrust.HIGH)


@pytest.fixture
def pods():
    return FakePods()


@pytest.fixture
def app(pods):
    adapters = MivaAdapters(
        tickets=SimulatedTicketing(), pager=SimulatedPager(), pods=pods, troubleshooter=FakeTroubleshooter()
    )
    return create_app(Settings(_env_file=None, mcp_internal_token="itok"), observability=False, adapters=adapters)


async def _call(app, tool, args):
    async with Client(app.state.mcp_servers["sre"]) as c:
        res = await c.call_tool(tool, {"incident_id": "console:s1", **args})
    assert not res.is_error, res.content
    return json.loads(res.content[0].text)


async def test_sre_reads_run_at_once(app):
    out = await _call(app, t.CHECK_POD_STATUS, {"channel": "CH-04"})
    assert out["ok"] and out["output"]["pods"][0]["status"] == "degraded"
    assert (await _call(app, t.TROUBLESHOOT, {"text": "CH-04 black"}))["ok"]


async def test_every_sre_action_waits_for_console_approval_even_low_tier(app, pods):
    out = await _call(app, t.RESTART_POD, {"channel": "CH-04", "system": "source"})
    assert out["status"] == "pending_approval" and not pods.restarts
    assert out["pending"]["risk_tier"] == "medium" and "restart_pod" in out["pending"]["readback"]
    low = await _call(app, t.TICKET_CREATE, {"title": "x"})
    assert low["status"] == "pending_approval", "low tier too: the SRE agent is under HITL for every action"
    assert low["pending"]["approver_roles"] == ["playout_sre", "shift_lead"]


async def test_approval_runs_it_once_and_a_rejection_drops_it(app, pods):
    d = app.state.dispatcher
    out = await _call(app, t.RESTART_POD, {"channel": "CH-04", "system": "source"})
    token = out["pending"]["token"]
    done = await d.approve(Approval(token=token, speaker=SRE, approved=True))
    assert done.ok and pods.restarts == [("CH-04", "source")]
    with pytest.raises(ApprovalError, match="already-used"):
        await d.approve(Approval(token=token, speaker=SRE, approved=True))
    out = await _call(app, t.RESTART_POD, {"channel": "CH-07", "system": "probe"})
    assert d.reject(out["pending"]["token"], "console:sre") and len(pods.restarts) == 1
    assert d.audit.entries[-1]["event"] == "rejected"


async def test_wrong_role_or_low_trust_cannot_approve(app, pods):
    d = app.state.dispatcher
    for speaker in (
        SRE.model_copy(update={"role": "operator"}),
        SRE.model_copy(update={"trust": SpeakerTrust.LOW}),
    ):
        out = await _call(app, t.RESTART_POD, {"channel": "CH-04", "system": "source"})
        with pytest.raises(ApprovalError):
            await d.approve(Approval(token=out["pending"]["token"], speaker=speaker, approved=True))
    assert pods.restarts == []


def test_reject_route_needs_the_internal_token(app):
    with TestClient(app) as c:
        assert c.post("/internal/approvals/x/reject").status_code == 401
        r = c.post("/internal/approvals/x/reject", headers={"Authorization": "Bearer itok"})
        assert r.json() == {"rejected": False}


def test_operator_agent_keeps_its_four_tools_and_no_hitl_override():
    from miva_mcp.guardrails.access import ToolAccess

    acc = ToolAccess.from_dir(Settings(_env_file=None).policy_dir)
    assert acc.action_approvers("operator") is None and acc.action_approvers("sre") == ["playout_sre", "shift_lead"]


async def test_simulator_adapter_requests():
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path, dict(req.url.params)))
        return httpx.Response(200, json=[] if req.method == "GET" else {"restarted": True})

    est = SimulatorEstate(
        Settings(_env_file=None), client=httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://s")
    )
    await est.pod_status("CH-04", None)
    await est.restart_pod("CH-04", "source")
    assert seen == [
        ("GET", "/pods", {"channel": "CH-04"}),
        ("POST", "/pods/restart", {"channel": "CH-04", "system": "source"}),
    ]


class FakeCloseDesk:
    def __init__(self):
        self.closes = []

    async def close_incident(self, incident_id, req):
        from miva_contracts.console import CloseOutcome

        self.closes.append((incident_id, req.requested_by, req.note))
        return CloseOutcome(incident_id=incident_id, action="close", status="closed", ticket_closed=True)


async def test_closing_an_incident_waits_for_the_console_and_carries_the_seat(pods):
    desk = FakeCloseDesk()
    adapters = MivaAdapters(tickets=SimulatedTicketing(), pager=SimulatedPager(), pods=pods, desk=desk)  # type: ignore[arg-type]
    app = create_app(Settings(_env_file=None, mcp_internal_token="itok"), observability=False, adapters=adapters)
    async with Client(app.state.mcp_servers["operator"]) as c:
        assert t.CLOSE_INCIDENT not in {x.name for x in (await c.list_tools()).tools}, "SRE console only"
    out = await _call(app, t.CLOSE_INCIDENT, {"incident": "INC-1a2b3c4d", "requested_by": "seat", "note": "fixed"})
    assert out["status"] == "pending_approval" and desk.closes == []
    done = await app.state.dispatcher.approve(Approval(token=out["pending"]["token"], speaker=SRE, approved=True))
    assert done.ok and done.output["ticket_closed"] and desk.closes == [("INC-1a2b3c4d", "seat", "fixed")]
    async with Client(app.state.mcp_servers["sre"]) as c:
        bad = await c.call_tool(t.CLOSE_INCIDENT, {"incident_id": "s", "incident": "rm -rf", "requested_by": "x"})
    assert bad.is_error, "only an incident id is accepted"


class FakeResumeDesk:
    def __init__(self):
        self.resumes = []

    async def resume_plan(self, incident_id, req):
        from miva_contracts.console import ResumePlanOutcome

        self.resumes.append((incident_id, req.requested_by))
        return ResumePlanOutcome(incident_id=incident_id, outcome="started", detail="asking again for step 4")


async def test_resume_plan_runs_at_once_for_the_bridge_and_the_sre_but_never_the_operator(pods):
    """It only asks again (the step's own action waits for a NEW approval), so no approval card for the request
    itself; who asked comes from the endpoint, never from the model."""
    desk = FakeResumeDesk()
    adapters = MivaAdapters(tickets=SimulatedTicketing(), pager=SimulatedPager(), pods=pods, desk=desk)  # type: ignore[arg-type]
    app = create_app(Settings(_env_file=None, mcp_internal_token="itok"), observability=False, adapters=adapters)
    async with Client(app.state.mcp_servers["operator"]) as c:
        assert t.RESUME_PLAN not in {x.name for x in (await c.list_tools()).tools}
    async with Client(app.state.mcp_servers["meeting"]) as c:
        tool = next(x for x in (await c.list_tools()).tools if x.name == t.RESUME_PLAN)
        assert "requested_by" not in tool.input_schema["properties"], "the model never names who asked"
        await c.call_tool(t.RESUME_PLAN, {"incident_id": "INC-1a2b3c4d"})  # on its bridge: the bridge's incident
    async with Client(app.state.mcp_servers["sre"]) as c:
        await c.call_tool(t.RESUME_PLAN, {"incident_id": "console-seat", "incident": "INC-9f9f9f9f"})
        bad = await c.call_tool(t.RESUME_PLAN, {"incident_id": "s", "incident": "rm -rf"})
    assert desk.resumes == [("INC-1a2b3c4d", "miva:meeting"), ("INC-9f9f9f9f", "miva:sre")]
    assert bad.is_error


class FakeCloseReviewDesk:
    def __init__(self):
        self.requests = []

    async def request_close(self, incident_id, req):
        from miva_contracts.console import CloseReviewRequestOutcome

        self.requests.append((incident_id, req.requested_by))
        return CloseReviewRequestOutcome(incident_id=incident_id, outcome="opened", on_bridge=True)


async def test_request_close_is_the_bridge_agents_alone_and_only_opens_the_review():
    """MIVA on the bridge may only put the close review on the SRE console (no approval card for that: the SRE's
    Close / Monitor is the decision). Not granted to the operator or the SRE console agent (it has close_incident)."""
    desk = FakeCloseReviewDesk()
    adapters = MivaAdapters(tickets=SimulatedTicketing(), pager=SimulatedPager(), desk=desk)  # type: ignore[arg-type]
    app = create_app(Settings(_env_file=None, mcp_internal_token="itok"), observability=False, adapters=adapters)
    for agent in ("operator", "sre", "backend"):
        async with Client(app.state.mcp_servers[agent]) as c:
            assert t.REQUEST_CLOSE not in {x.name for x in (await c.list_tools()).tools}, agent
    async with Client(app.state.mcp_servers["meeting"]) as c:
        tool = next(x for x in (await c.list_tools()).tools if x.name == t.REQUEST_CLOSE)
        assert "requested_by" not in tool.input_schema["properties"], "the model never names who asked"
        out = await c.call_tool(t.REQUEST_CLOSE, {"incident_id": "INC-1a2b3c4d"})
        bad = await c.call_tool(t.REQUEST_CLOSE, {"incident_id": "INC-1a2b3c4d", "incident": "rm -rf"})
    assert not out.is_error and bad.is_error
    assert desk.requests == [("INC-1a2b3c4d", "miva:meeting")]


class FakeRestartDesk:
    def __init__(self):
        self.requests = []

    async def request_restart(self, incident_id, req):
        from miva_contracts.console import RestartOutcome

        self.requests.append((incident_id, req.system, req.requested_by))
        return RestartOutcome(incident_id=incident_id, outcome="started", detail="waiting for Approve")


async def test_request_restart_is_the_bridge_agents_and_only_posts_the_plan_step():
    """A person on the bridge asks MIVA to restart the encoder: the backend posts it as the next plan step (whose
    restart_pod waits for Approve on the SRE console). No approval card for the request itself; who asked comes from
    the endpoint; only an estate system is accepted."""
    desk = FakeRestartDesk()
    adapters = MivaAdapters(tickets=SimulatedTicketing(), pager=SimulatedPager(), desk=desk)  # type: ignore[arg-type]
    app = create_app(Settings(_env_file=None, mcp_internal_token="itok"), observability=False, adapters=adapters)
    for agent in ("operator", "sre", "backend"):
        async with Client(app.state.mcp_servers[agent]) as c:
            assert t.REQUEST_RESTART not in {x.name for x in (await c.list_tools()).tools}, agent
    async with Client(app.state.mcp_servers["meeting"]) as c:
        tool = next(x for x in (await c.list_tools()).tools if x.name == t.REQUEST_RESTART)
        assert "requested_by" not in tool.input_schema["properties"], "the model never names who asked"
        out = await c.call_tool(t.REQUEST_RESTART, {"incident_id": "INC-1a2b3c4d", "system": "encoder"})
        bad = await c.call_tool(t.REQUEST_RESTART, {"incident_id": "INC-1a2b3c4d", "system": "rm -rf"})
    assert not out.is_error and bad.is_error
    assert desk.requests == [("INC-1a2b3c4d", "encoder", "miva:meeting")]


class FakeActionDesk:
    def __init__(self):
        self.records = []

    async def record_action(self, rec):
        from miva_contracts.console import ActionRecorded

        self.records.append(rec)
        return ActionRecorded(incident_id="INC-1a2b3c4d", recorded=True)


async def test_an_approved_action_from_the_console_is_put_on_its_incident(pods):
    """ "Restart the encoder" asked on the SRE console: once a person approves it, the backend's action log gets it
    (tool, args, who approved: from the approval, never a model) so the incident, ticket and learning loop know."""
    desk = FakeActionDesk()
    adapters = MivaAdapters(tickets=SimulatedTicketing(), pager=SimulatedPager(), pods=pods, desk=desk)  # type: ignore[arg-type]
    app = create_app(Settings(_env_file=None, mcp_internal_token="itok"), observability=False, adapters=adapters)
    d = app.state.dispatcher
    out = await _call(app, t.RESTART_POD, {"channel": "CH-07", "system": "encoder"})
    assert desk.records == [], "nothing is recorded before a person approves"
    done = await d.approve(Approval(token=out["pending"]["token"], speaker=SRE, approved=True))
    [rec] = desk.records
    assert done.ok and rec.tool == "restart_pod" and rec.args == {"channel": "CH-07", "system": "encoder"}
    assert rec.agent == "sre" and rec.approved_by == "SRE console" and rec.result == "cleared source_feed_loss"
