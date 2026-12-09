"""Tool access per agent (policies/tool_access.yaml). Guardrail tests: never skip or weaken them."""

import json
from pathlib import Path

import pytest
from mcp import Client
from miva_config import Settings
from miva_contracts import ActionRequest
from miva_contracts.handoff import HandoffResult, HandoffRoute
from miva_contracts.incident import IncidentReportOutcome
from miva_contracts.operator import (
    BridgeResult,
    ChannelLogs,
    OnCallPageResult,
    ReportOutcome,
)
from miva_contracts.retrieval import DocumentSearchResult, IncidentSearchResult, SearchStats
from miva_mcp import bindings as t
from miva_mcp.adapters.pager import SimulatedPager
from miva_mcp.adapters.phone import SimulatedPhone
from miva_mcp.adapters.ticketing import SimulatedTicketing
from miva_mcp.bindings import MivaAdapters
from miva_mcp.guardrails.access import AccessPolicyError, ToolAccess
from miva_mcp.guardrails.policy_engine import PolicyEngine
from miva_mcp.main import create_app

POLICY_DIR = Settings(_env_file=None).policy_dir
OPERATOR_TOOLS = {
    t.CHECK_LOGS_OF_CHANNEL, t.CREATE_TICKET, t.CALL_ONCALL_SRE, t.CREATE_BRIDGE, t.SEARCH_PAST_INCIDENTS,
    t.SEARCH_DOCUMENTS,
}  # fmt: skip


class FakeDesk:
    def __init__(self):
        self.calls = []

    async def channel_logs(self, channel, minutes, limit):
        self.calls.append(("logs", channel, minutes, limit))
        return ChannelLogs(channel=channel, minutes=minutes)

    async def submit_report(self, report):
        self.calls.append(("report", report))
        return ReportOutcome(
            incident_id="INC-1", merged=False, severity="SEV2", ticket_id="T-1001", ticket_reused=False
        )

    async def page_oncall(self, req):
        self.calls.append(("page", req))
        return OnCallPageResult(paged=True, team="playout_sre", person="Lena Fischer")

    async def open_bridge(self, req):
        self.calls.append(("bridge", req))
        return BridgeResult(status="creating", incident_id="INC-1")

    async def report_incident(self, report):
        self.calls.append(("incident", report))
        return IncidentReportOutcome(incident_id="INC-2", merged=False, severity="SEV2", status="escalated")

    async def handoff(self, req):
        self.calls.append(("handoff", req))
        route = HandoffRoute(target="troubleshooting_agent", source="jev", row="plan")
        return HandoffResult(route=route, status="answered", detail="plan ready")


@pytest.fixture
def desk():
    return FakeDesk()


class FakeKnowledge:
    def __init__(self):
        self.requests = []

    async def search_incidents(self, req):
        self.requests.append(req)
        return IncidentSearchResult(query=req.query, sufficient=False, stats=SearchStats(candidates=0, reranker="x",
                                                                                         min_score=0.3))  # fmt: skip

    async def search_documents(self, req):
        self.requests.append(req)
        return DocumentSearchResult(query=req.query, sufficient=False, reason="nothing relevant enough",
                                    stats=SearchStats(candidates=3, reranker="x", min_score=0.3))  # fmt: skip


@pytest.fixture
def knowledge():
    return FakeKnowledge()


@pytest.fixture
def phone():
    return SimulatedPhone()


@pytest.fixture
def app(desk, knowledge, phone):
    adapters = MivaAdapters(
        tickets=SimulatedTicketing(), pager=SimulatedPager(), phone=phone, desk=desk, knowledge=knowledge
    )
    return create_app(Settings(_env_file=None), observability=False, adapters=adapters)


async def _tools(app, agent):
    async with Client(app.state.mcp_servers[agent]) as c:
        return {x.name for x in (await c.list_tools()).tools}


async def _call(app, agent, tool, args):
    async with Client(app.state.mcp_servers[agent]) as c:
        res = await c.call_tool(tool, args)
    return res, (json.loads(res.content[0].text) if not res.is_error else None)


def test_every_listed_tool_has_a_risk_tier_and_operator_tools_need_no_approval():
    access = ToolAccess.from_dir(POLICY_DIR)
    policy = PolicyEngine.from_dir(POLICY_DIR)
    assert set(access.agents) == {"backend", "meeting", "operator", "sre", "executor", "phone_caller"}
    for agent in access.agents:
        for tool in access.tools_for(agent):
            assert policy.evaluate(tool).allowed, f"{agent}: {tool} needs an actions.yaml entry"
    assert access.tools_for("operator") == OPERATOR_TOOLS
    for tool in OPERATOR_TOOLS:
        assert not policy.evaluate(tool).needs_approval


def test_a_tool_without_a_risk_tier_cannot_be_granted(tmp_path: Path):
    (tmp_path / "actions.yaml").write_text("tools:\n  ticket_search: { tier: read_only }\n")
    (tmp_path / "tool_access.yaml").write_text("agents:\n  operator: { tools: [ticket_search, format_disk] }\n")
    with pytest.raises(AccessPolicyError, match="format_disk"):
        ToolAccess.from_dir(tmp_path)


def test_unknown_agent_and_unlisted_tool_are_denied():
    access = ToolAccess.from_dir(POLICY_DIR)
    assert not access.check("intruder", t.TICKET_SEARCH).allowed
    assert not access.check("operator", t.TICKET_CREATE).allowed, "operators raise tickets only via create_ticket"
    assert not access.check("meeting", t.CREATE_TICKET).allowed
    assert access.check("operator", t.CREATE_TICKET).allowed


async def test_each_agent_sees_only_its_own_tools(app):
    assert await _tools(app, "operator") == OPERATOR_TOOLS
    sre = await _tools(app, "sre")
    assert OPERATOR_TOOLS | {t.RESTART_POD, t.TROUBLESHOOT, t.CHECK_POD_STATUS, t.MEET_END} <= sre, (
        "SRE: maximum access"
    )
    backend = await _tools(app, "backend")
    assert {t.TICKET_CREATE, t.PAGE_TEAM, t.MEETING_CREATE} <= backend and not backend & OPERATOR_TOOLS


async def test_dispatcher_refuses_an_agent_calling_outside_its_list(app):
    d = app.state.dispatcher
    req = ActionRequest(incident_id="INC-1", tool=t.TICKET_CREATE, args={"title": "x"}, requested_by="operator")
    out = await d.request(req)
    assert out.status == "denied" and "may not call" in out.error
    assert d.audit.entries[-1]["event"] == "denied"
    out = await d.request(req.model_copy(update={"requested_by": "nobody"}))
    assert out.status == "denied" and "unknown agent" in out.error


async def test_operator_tools_reach_the_desk_with_the_seat_from_the_client(app, desk):
    _, out = await _call(app, "operator", t.CHECK_LOGS_OF_CHANNEL, {"incident_id": "CON-1", "channel": "CH-04"})
    assert out["ok"] and desk.calls[0] == ("logs", "CH-04", 10, 40)
    report = {
        "incident_id": "CON-1",
        "channel": "CH-04",
        "side": "A",
        "symptom": "black picture",
        "started": "two minutes ago",
        "on_air": True,
        "viewer_impact": "viewers see black",
        "reported_by": "console:seat-1",
        "alarms": [{"source_id": "CH-04-A", "kind": "black", "severity": "critical"}],
    }
    _, out = await _call(app, "operator", t.CREATE_TICKET, report)
    assert out["ok"] and out["output"]["ticket_id"] == "T-1001"
    sent = desk.calls[1][1]
    assert sent.reported_by == "console:seat-1" and sent.alarms[0].kind == "black"
    args = {"incident_id": "CON-1", "channel": "CH-04", "reason": "black on air", "requested_by": "console:seat-1"}
    _, out = await _call(app, "operator", t.CALL_ONCALL_SRE, args)
    assert out["output"]["person"] == "Lena Fischer"
    _, out = await _call(
        app, "operator", t.CREATE_BRIDGE, {"incident_id": "CON-1", "channel": "CH-04", "requested_by": "s"}
    )
    assert out["output"]["status"] == "creating"


async def test_knowledge_searches_carry_the_endpoints_agent_as_caller_never_the_models(app, knowledge):
    args = {"incident_id": "CON-1", "query": "lip sync drifting on CH-04"}
    _, out = await _call(app, "operator", t.SEARCH_DOCUMENTS, args)
    assert out["ok"] and out["output"]["enough_to_go_on"] is False and out["output"]["reason"]
    _, out = await _call(app, "sre", t.SEARCH_PAST_INCIDENTS, args)
    assert out["ok"] and out["output"]["found"] == 0
    assert [r.caller for r in knowledge.requests] == ["operator", "sre"]
    # a model cannot claim a wider caller: the argument does not exist on the tool
    res, _ = await _call(app, "operator", t.SEARCH_DOCUMENTS, args | {"caller": "system"})
    assert res.is_error or knowledge.requests[-1].caller == "operator"
    assert all(r.caller != "system" for r in knowledge.requests)
    assert t.SEARCH_DOCUMENTS not in await _tools(app, "executor")  # not granted: never declared


async def test_operator_tools_validate_before_the_desk(app, desk):
    res, _ = await _call(app, "operator", t.CHECK_LOGS_OF_CHANNEL, {"incident_id": "C", "channel": "CH 04; rm -rf"})
    assert res.is_error and desk.calls == []


async def test_page_team_reaches_the_pager_for_the_backend(app):
    args = {"incident_id": "INC-1", "team": "playout_sre", "person": "lena@example.com", "summary": "CH-04 black"}
    _, out = await _call(app, "backend", t.PAGE_TEAM, args)
    assert out["ok"] and out["output"]["delivered"] and out["output"]["page_id"] == "PG-0001"


async def test_phone_call_is_the_backends_and_names_people_never_numbers(app, phone):
    args = {"incident_id": "INC-1", "people": ["lena@example.com", "asha@example.com"], "severity": "SEV1",
            "channel": "CH-04", "on_air": True, "summary": "black"}  # fmt: skip
    _, out = await _call(app, "backend", t.PHONE_CALL, args)
    assert out["ok"] and out["output"]["accepted"] and phone.requests[0].people[0] == "lena@example.com"
    bad, _ = await _call(app, "backend", t.PHONE_CALL, {**args, "people": ["+447700900123"]})
    assert bad.is_error and len(phone.requests) == 1  # a number is not a person: refused by the schema
    for agent in ("operator", "meeting", "sre", "executor"):
        assert t.PHONE_CALL not in await _tools(app, agent)


def test_the_executor_runs_reads_at_once_and_every_action_waits_for_a_person():
    access = ToolAccess.from_dir(POLICY_DIR)
    policy = PolicyEngine.from_dir(POLICY_DIR)
    tools = access.tools_for("executor")
    assert t.RESTART_POD in tools and t.CHECK_POD_STATUS in tools
    assert not tools & {t.HANDOFF, t.REPORT_INCIDENT, t.MEET_END, t.TICKET_CREATE}, "the executor only runs the plan"
    assert access.action_approvers("executor"), "every executor action needs a person's approval"
    assert policy.evaluate(t.HANDOFF).tier == "read_only", "a handoff only routes; it changes nothing itself"


async def test_executor_action_waits_for_approval_and_reads_run(app):
    d = app.state.dispatcher
    act = ActionRequest(
        incident_id="INC-9", tool=t.RESTART_POD, args={"channel": "CH-04", "system": "playout"}, requested_by="executor"
    )
    out = await d.request(act)
    assert out.status == "pending_approval" and set(out.pending.approver_roles) == {"playout_sre", "shift_lead"}
    denied = await d.request(act.model_copy(update={"tool": t.MEET_END, "args": {}}))
    assert denied.status == "denied", "a tool outside the executor's list is refused"


async def test_sre_reports_an_incident_and_hands_off_with_the_seat_from_the_client(app, desk):
    assert {t.REPORT_INCIDENT, t.HANDOFF} <= await _tools(app, "sre")
    assert t.HANDOFF not in await _tools(app, "operator")
    args = {"incident_id": "C", "channel": "CH-04", "issue": "black on air", "on_air": True, "reported_by": "seat"}
    res, out = await _call(app, "sre", t.REPORT_INCIDENT, args)
    assert out["status"] == "pending_approval", "an SRE console action waits for the console approval"
    _, out = await _call(
        app, "sre", t.HANDOFF, {"incident_id": "C", "text": "plan for CH-04 black", "requested_by": "seat"}
    )
    assert out["ok"] and out["output"]["status"] == "answered"
    assert desk.calls[-1][0] == "handoff" and desk.calls[-1][1].requested_by == "seat"
