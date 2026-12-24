"""miva-phone-mcp: the paired phone's tools on their own MCP endpoint, behind the shared dispatcher.
Guardrail tests: never skip or weaken them. Numbers here are fictional."""

import json
from datetime import UTC, datetime

import httpx
import pytest
from mcp import Client
from miva_config import Settings
from miva_contracts import Approval, Speaker, SpeakerTrust
from miva_contracts.call_audio import AutoAnswerState, CallDeskResult, ReportResult
from miva_contracts.events import CloudEvent, KafkaRelayStatus
from miva_contracts.phone import (
    BluetoothState,
    CallActionResult,
    CallHistoryEntry,
    Contact,
    ContactList,
    ContactMatch,
    ContactNumber,
    ContactsRefreshResult,
    DialResult,
    PhoneCall,
    PhoneStatus,
)
from miva_mcp.adapters.phone_edge import EdgeHandset, scrub
from miva_mcp.bindings import MivaAdapters
from miva_mcp.guardrails.access import ToolAccess
from miva_mcp.guardrails.policy_engine import PolicyEngine
from miva_mcp.main import create_app
from miva_mcp.phone import PHONE_TOOLS, SERVER_NAME
from miva_mcp.phone import bindings as p

POLICY_DIR = Settings(_env_file=None).policy_dir
READS = {p.PHONE_STATUS, p.LIST_CALLS, p.GET_MISSEDCALLS, p.LAST_CALLED, p.GET_CONTACTS, p.GET_NUMBER,
         p.RECENT_EVENTS, p.RELAY_STATUS, p.GET_AUTO_ANSWER}  # fmt: skip
CALL_ACTIONS = {p.DIAL_NUMBER, p.DIAL_CONTACT, p.ANSWER_CALL, p.HANG_UP, p.HANG_UP_ALL, p.PUT_ON_HOLD,
                p.RELEASE_ON_HOLD, p.SEND_TONES, p.DISCONNECT_BLUETOOTH}  # fmt: skip
SRE = Speaker(speaker_id="console:sre", display_name="SRE console", role="playout_sre", trust=SpeakerTrust.HIGH)
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


class FakeHandset:
    def __init__(self):
        self.calls_made: list[tuple] = []

    def _done(self, action, call_id=None):
        return CallActionResult(action=action, call_id=call_id, calls=[])

    async def status(self):
        return PhoneStatus(adapter_powered=True, bluetooth=BluetoothState(paired=True, connected=True, telephony=True))

    async def calls(self):
        return [PhoneCall(id="call1", number="+919845000001", state="active")]

    async def dial_number(self, number):
        self.calls_made.append(("dial", number))
        return DialResult(number=number, call=PhoneCall(id="call1", number=number, state="dialing"))

    async def dial_contact(self, name, label):
        self.calls_made.append(("dial_contact", name, label))
        return DialResult(number="+919845000002", name=name)

    async def answer_call(self, call_id):
        self.calls_made.append(("answer", call_id))
        return self._done("answer_call", call_id)

    async def hang_up(self, call_id):
        self.calls_made.append(("hang_up", call_id))
        return self._done("hang_up", call_id)

    async def hang_up_all(self):
        self.calls_made.append(("hang_up_all",))
        return self._done("hang_up_all")

    async def put_on_hold(self):
        return self._done("put_on_hold")

    async def release_on_hold(self):
        return self._done("release_on_hold")

    async def send_tones(self, tones):
        self.calls_made.append(("tones", tones))
        return self._done("send_tones")

    async def missed_calls(self, limit):
        return [CallHistoryEntry(kind="missed", name="Asha Rao", number="+919845000003", at=NOW)][:limit]

    async def last_called(self):
        return None

    async def get_contacts(self, refresh):
        return ContactList(contacts=[Contact(name="Asha Rao", numbers=[ContactNumber(number="+919845000003")])])

    async def get_number(self, name):
        return ContactMatch(query=name, contacts=[])

    async def refresh_contacts(self):
        return ContactsRefreshResult(contacts=1, numbers=1, refreshed_at=NOW)

    async def connect(self):
        self.calls_made.append(("connect",))
        return BluetoothState(paired=True, connected=True, telephony=True)

    async def disconnect(self):
        self.calls_made.append(("disconnect",))
        return BluetoothState(paired=True, connected=False)

    async def recent_events(self, limit, type):
        ev = CloudEvent(id="e1", source="/miva/phone-edge", type="com.miva.call.dtmf_sent.v1", subject="call/c-1",
                        time=NOW, seq=3, data={"digits": "1234#", "call_id": "call1"})  # fmt: skip
        return [ev]

    async def relay_status(self):
        return KafkaRelayStatus(enabled=True, connected=True, lag=0)


class FakeDesk:
    def __init__(self):
        self.briefs, self.owner, self.messages = [], [], []

    async def put_brief(self, brief):
        self.briefs.append(brief)
        return CallDeskResult(ok=True)

    async def owner_request(self, req):
        self.owner.append(req)
        return CallDeskResult(ok=True, detail="the owner is notified")

    async def take_message(self, msg):
        self.messages.append(msg)
        return CallDeskResult(ok=True)

    async def report(self, upd):
        self.reports = [*getattr(self, "reports", []), upd]
        return ReportResult(ok=True, complete=upd.submit, submitted=upd.submit, ask_next=[] if upd.submit else ["Name"])

    async def auto_answer(self):
        return getattr(self, "switch", AutoAnswerState(enabled=True))

    async def set_auto_answer(self, change):
        self.switch = AutoAnswerState(enabled=change.enabled, by=change.by, at=NOW)
        return self.switch


@pytest.fixture
def handset():
    return FakeHandset()


@pytest.fixture
def desk():
    return FakeDesk()


@pytest.fixture
def app(handset, desk):
    adapters = MivaAdapters(handset=handset, call_desk=desk)
    return create_app(Settings(_env_file=None), observability=False, adapters=adapters)


async def _call(app, tool, args=None, agent="sre", incident="console:s1"):
    async with Client(app.state.phone_mcp_servers[agent]) as c:
        res = await c.call_tool(tool, {"incident_id": incident, **(args or {})})
    return res, (json.loads(res.content[0].text) if not res.is_error else None)


DIAL = {"message": "tell him I won't be available for the shift today", "requested_by": "console:seat-1"}
SRE_PHONE = {p.GET_NUMBER, p.DIAL_NUMBER, p.HANG_UP, p.PHONE_STATUS, p.CONNECT_BLUETOOTH, p.DISCONNECT_BLUETOOTH,
             p.GET_AUTO_ANSWER, p.SET_AUTO_ANSWER}  # fmt: skip
CALLER = {p.ANSWER_INCOMING_CALL, p.END_CALL, p.ASK_OWNER, p.TAKE_MESSAGE, p.PRESS_MENU_KEY, p.FILL_REPORT,
          p.SUBMIT_REPORT}  # fmt: skip


# ----------------------------------------------------------------------------------------------- policy


def test_every_phone_tool_has_a_tier_and_every_console_call_action_needs_a_person():
    policy = PolicyEngine.from_dir(POLICY_DIR)
    for tool in PHONE_TOOLS:
        assert policy.evaluate(tool).allowed, f"{tool} needs an actions.yaml entry"
    for tool in READS:
        assert policy.evaluate(tool).tier == "read_only", tool
    for tool in CALL_ACTIONS:
        d = policy.evaluate(tool)
        assert d.needs_approval and set(d.approver_roles) == {"playout_sre", "shift_lead"}, tool
    for tool in CALLER:
        assert policy.evaluate(tool).tier == "low", f"{tool}: the caller agent acts on its own call without approval"


def test_the_sre_console_gets_its_phone_tools_and_the_caller_agent_its_own():
    access = ToolAccess.from_dir(POLICY_DIR)
    assert access.tools_for("sre") & PHONE_TOOLS == SRE_PHONE
    assert access.tools_for("phone_caller") == CALLER
    assert access.action_approvers("phone_caller") is None, "the caller agent answers and ends calls on its own"
    for agent in set(access.agents) - {"sre", "phone_caller"}:
        assert not access.tools_for(agent) & PHONE_TOOLS, agent
    assert not access.check("phone_caller", p.DIAL_NUMBER).allowed, "the caller agent never places calls"
    assert not access.check("sre", p.END_CALL).allowed


async def test_miva_phone_mcp_endpoints_carry_exactly_each_agents_phone_tools(app):
    assert set(app.state.phone_mcp_servers) == {"sre", "phone_caller"}
    for agent, want in (("sre", SRE_PHONE), ("phone_caller", CALLER)):
        async with Client(app.state.phone_mcp_servers[agent]) as c:
            assert c.server_info.name == SERVER_NAME and "approval" in (c.instructions or "")
            tools = {x.name: x for x in (await c.list_tools()).tools}
        assert set(tools) == want, agent
        assert all("incident_id" in x.input_schema["required"] for x in tools.values())
    async with Client(app.state.mcp_servers["sre"]) as c:
        main = {x.name for x in (await c.list_tools()).tools}
    assert not main & PHONE_TOOLS, "the main SRE endpoint does not carry the phone tools"


# ----------------------------------------------------------------------------------------------- calls


async def test_bindings_the_console_does_not_see_still_redact_keypad_digits(app):
    fn = app.state.dispatcher.registry.get(p.RECENT_EVENTS)
    data = (await fn(limit=5, type="call."))["events"][0]["data"]
    assert "digits" not in data and data["keys"] == 5
    assert (await app.state.dispatcher.registry.get(p.LAST_CALLED)()) == {"last": None}


async def test_a_dial_needs_its_message_waits_for_approval_then_briefs_miva_before_it_rings(app, handset, desk):
    res, _ = await _call(app, p.DIAL_NUMBER, {"number": "+91 98450 00001", "requested_by": "s"})
    assert res.is_error, "no message, no call: the agent must ask what the call is for"
    _, out = await _call(app, p.DIAL_NUMBER, {"number": "+91 98450 00001", "contact_name": "Asha Rao", **DIAL})
    assert out["status"] == "pending_approval" and handset.calls_made == [] and desk.briefs == []
    readback = out["pending"]["readback"]
    assert readback.startswith("Call Asha Rao and tell them: tell him I won't") and "98450" not in readback
    done = await app.state.dispatcher.approve(Approval(token=out["pending"]["token"], speaker=SRE, approved=True))
    assert done.ok and handset.calls_made == [("dial", "+919845000001")], "the cleaned, dialable form is dialled"
    b = desk.briefs[0]
    assert (b.number, b.contact_name, b.requested_by) == ("+919845000001", "Asha Rao", "console:seat-1")
    assert b.message == DIAL["message"]


async def test_every_dial_miva_places_leaves_a_brief_so_miva_wss_knows_the_call_is_its_own(app, handset, desk):
    await app.state.dispatcher.registry.get(p.DIAL_NUMBER)(number="+91 98450 00002")  # no message
    assert [(b.number, b.message) for b in desk.briefs] == [("+919845000002", None)]
    assert handset.calls_made == [("dial", "+919845000002")]


async def test_a_number_outside_india_never_becomes_a_request(app, handset):
    for bad in ("+44 7700 900123", "+1 555 0100", "99999"):
        res, _ = await _call(app, p.DIAL_NUMBER, {"number": bad, **DIAL})
        assert res.is_error, bad
    assert handset.calls_made == []
    assert not any(e["event"] == "request" for e in app.state.dispatcher.audit.entries)


async def test_the_caller_agent_answers_ends_asks_and_takes_messages_without_approval(app, handset, desk):
    sid = "PCA-0123456789ab"
    _, out = await _call(app, p.ANSWER_INCOMING_CALL, {"call_id": "call1"}, agent="phone_caller", incident=sid)
    assert out["ok"] and handset.calls_made == [("answer", "call1")]
    _, out = await _call(app, p.ASK_OWNER, {"reason": "Asha from the NOC wants Jemuel"}, "phone_caller", sid)
    assert out["ok"] and desk.owner[0].session_id == sid, "the session comes from the transport (incident_id)"
    args = {"message": "call back about tonight's shift", "caller_name": "Asha"}
    _, out = await _call(app, p.TAKE_MESSAGE, args, "phone_caller", sid)
    assert out["ok"] and desk.messages[0].message.startswith("call back") and desk.messages[0].session_id == sid
    _, out = await _call(app, p.END_CALL, {"call_id": "call1"}, "phone_caller", sid)
    assert out["ok"] and handset.calls_made[-1] == ("hang_up", "call1")


async def test_a_call_cue_presses_exactly_one_menu_key_without_approval(app, handset):
    _, out = await _call(app, p.PRESS_MENU_KEY, {"key": "1"}, "phone_caller", "PCA-0123456789ab")
    assert out["ok"] and handset.calls_made == [("tones", "1")]
    for bad in ("12", "", "A", "1#"):  # one key, digits * # only: never a PIN or a sequence
        res, _ = await _call(app, p.PRESS_MENU_KEY, {"key": bad}, "phone_caller", "PCA-0123456789ab")
        assert res.is_error, bad
    assert handset.calls_made == [("tones", "1")]
    res, _ = await _call(app, p.PRESS_MENU_KEY, {"key": "1"})  # the SRE agent has no such tool
    assert res.is_error


async def test_the_caller_agent_fills_and_submits_its_calls_form_through_miva_wss(app, desk):
    sid = "PCA-0123456789ab"
    entries = [{"field": "core", "value": "3 and 5"}, {"field": "on_air", "value": "yes"}]
    _, out = await _call(app, p.FILL_REPORT, {"entries": entries}, "phone_caller", sid)
    assert out["ok"] and out["output"]["ask_next"] == ["Name"], "the voice hears what is still to ask"
    assert desk.reports[0].session_id == sid and [e.field for e in desk.reports[0].entries] == ["core", "on_air"]
    _, out = await _call(app, p.SUBMIT_REPORT, {}, "phone_caller", sid)
    assert out["output"]["submitted"] and desk.reports[1].submit
    res, _ = await _call(app, p.FILL_REPORT, {"entries": []}, "phone_caller", sid)
    assert res.is_error, "nothing to fill is refused"
    res, _ = await _call(app, p.FILL_REPORT, {"entries": entries})  # the SRE agent has no such tool
    assert res.is_error


async def test_the_sre_agents_phone_controls_wait_for_the_console_approval(app, handset, desk):
    _, out = await _call(app, p.GET_AUTO_ANSWER)
    assert out["ok"] and out["output"]["enabled"] is True, "reading the switch needs no approval"
    _, out = await _call(app, p.SET_AUTO_ANSWER, {"enabled": False, "requested_by": "console:seat-1"})
    assert out["status"] == "pending_approval" and not hasattr(desk, "switch")
    assert "off" in out["pending"]["readback"] and "ringing" in out["pending"]["readback"]
    done = await app.state.dispatcher.approve(Approval(token=out["pending"]["token"], speaker=SRE, approved=True))
    assert done.ok and desk.switch.enabled is False and desk.switch.by == "console:seat-1", "who: the seat, from code"
    for tool in (p.CONNECT_BLUETOOTH, p.DISCONNECT_BLUETOOTH):
        _, out = await _call(app, tool)
        assert out["status"] == "pending_approval", tool
    assert handset.calls_made == [], "the link is never touched before a person approves"
    _, out = await _call(app, p.PHONE_STATUS)
    assert out["ok"] and out["output"]["bluetooth"]["connected"]


async def test_a_persons_own_phone_controls_run_through_the_internal_route_only(handset):
    from fastapi.testclient import TestClient

    adapters = MivaAdapters(handset=handset, call_desk=FakeDesk())
    app = create_app(Settings(_env_file=None, mcp_internal_token="itok"), observability=False, adapters=adapters)
    auth = {"Authorization": "Bearer itok"}
    with TestClient(app) as c:
        r = c.post("/internal/phone/controls", json={"tool": "disconnect_bluetooth", "by": "asha"}, headers=auth)
        assert r.json()["ok"] and handset.calls_made == [("disconnect",)], "the person's press is the approval"
        r = c.post("/internal/phone/controls", json={"tool": "phone_status", "by": "asha"}, headers=auth)
        assert r.json()["output"]["bluetooth"]["paired"]
        for tool in ("dial_number", "hang_up", "set_auto_answer"):  # only the link and its status
            assert (
                c.post("/internal/phone/controls", json={"tool": tool, "by": "asha"}, headers=auth).status_code == 422
            )
        assert c.post("/internal/phone/controls", json={"tool": "connect_bluetooth", "by": "asha"}).status_code == 401
    assert handset.calls_made == [("disconnect",)]
    person = [e for e in app.state.dispatcher.audit.entries if e["event"] == "person"]
    assert [(e["tool"], e["by"]) for e in person] == [("disconnect_bluetooth", "asha"), ("phone_status", "asha")]


async def test_kill_switch_stops_phone_actions_but_not_reads(app, handset):
    app.state.dispatcher.actions_enabled = False
    _, out = await _call(app, p.HANG_UP, {})
    assert out["status"] == "denied" and "kill switch" in out["error"]
    _, out = await _call(app, p.END_CALL, {"call_id": "call1"}, "phone_caller", "PCA-1")
    assert out["status"] == "denied", "the caller agent is stopped by the kill switch too"
    _, out = await _call(app, p.GET_NUMBER, {"name": "Asha"})
    assert out["ok"]
    assert handset.calls_made == []


async def test_no_handset_configured_is_a_tool_error_not_a_crash():
    app = create_app(Settings(_env_file=None), observability=False, adapters=MivaAdapters())
    _, out = await _call(app, p.GET_NUMBER, {"name": "Asha"})
    assert out["ok"] is False and "not configured" in out["error"]


# ----------------------------------------------------------------------------------------------- HTTP adapter


def _edge(handler):
    client = httpx.AsyncClient(base_url="http://edge", transport=httpx.MockTransport(handler),
                               headers={"Authorization": "Bearer tok"})  # fmt: skip
    return EdgeHandset(Settings(_env_file=None), client=client)


async def test_adapter_speaks_the_edge_routes_and_parses_contracts():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.raw_path.decode(), req.headers.get("authorization")))
        if req.url.path == "/calls" and req.method == "POST":
            assert json.loads(req.content) == {"number": "+919845000001"}
            return httpx.Response(200, json={"number": "+919845000001", "call": {"id": "call1", "state": "dialing"}})
        if req.url.path.startswith("/contacts/"):
            return httpx.Response(200, json={"query": "Asha Rao", "contacts": []})
        if req.url.path == "/calls/missed":
            return httpx.Response(200, json=[{"kind": "missed", "name": "Asha Rao"}])
        if req.url.path == "/calls/last":
            return httpx.Response(200, content=b"null", headers={"content-type": "application/json"})
        return httpx.Response(404, json={"detail": "nope"})

    edge = _edge(handler)
    dialled = await edge.dial_number("+919845000001")
    assert dialled.call and dialled.call.state == "dialing"
    assert (await edge.get_number("Asha Rao/x")).query == "Asha Rao"
    assert (await edge.missed_calls(5))[0].kind == "missed"
    assert await edge.last_called() is None
    assert seen[1][1] == "/contacts/Asha%20Rao%2Fx/number", "a name cannot walk to another route"
    assert seen[2][1] == "/calls/missed?limit=5"
    assert all(h == "Bearer tok" for *_, h in seen)


async def test_adapter_turns_a_refusal_into_a_scrubbed_error_with_the_choices():
    def handler(req: httpx.Request) -> httpx.Response:
        body = {"detail": "a call is already in progress with +919845000001",
                "calls": [{"id": "call1", "number": "+919845000001", "state": "active"}]}  # fmt: skip
        return httpx.Response(409, json=body)

    with pytest.raises(RuntimeError) as e:
        await _edge(handler).dial_number("+919845000002")
    msg = str(e.value)
    assert "409" in msg and "call1 active" in msg and "9845000001" not in msg


async def test_adapter_reports_an_unreachable_edge():
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(RuntimeError, match="unreachable"):
        await _edge(handler).status()


def test_scrub_masks_numbers_but_keeps_call_ids():
    assert scrub("dial +91 98450 00001 on call1") == "dial +91…001 on call1"


async def test_a_carrier_short_code_can_be_asked_for_but_an_emergency_number_never(app, handset):
    _, out = await _call(app, p.DIAL_NUMBER, {"number": "121", **DIAL})
    assert out["status"] == "pending_approval" and out["pending"]["readback"].startswith("Call 121 and tell them")
    for code in ("112", "100", "108"):
        res, _ = await _call(app, p.DIAL_NUMBER, {"number": code, **DIAL})
        assert res.is_error, code
    assert handset.calls_made == []


async def test_call_desk_adapter_posts_the_contract_models_to_miva_wss():
    from miva_contracts.call_audio import CallBrief, OwnerRequest
    from miva_mcp.adapters.call_desk import MivaWssCallDesk

    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.path, json.loads(req.content), req.headers["authorization"]))
        if req.url.path.endswith("owner-request"):
            return httpx.Response(404, json={"detail": "no such call"})
        return httpx.Response(200, json={"ok": True, "detail": "stored"})

    client = httpx.AsyncClient(base_url="http://wss", transport=httpx.MockTransport(handler),
                               headers={"Authorization": "Bearer t"})  # fmt: skip
    d = MivaWssCallDesk(Settings(_env_file=None), client=client)
    assert (await d.put_brief(CallBrief(number="121", message="test"))).ok
    with pytest.raises(RuntimeError, match="404"):
        await d.owner_request(OwnerRequest(session_id="PCA-1", reason="wants Jemuel"))
    assert seen[0][0] == "/phone/briefs" and seen[0][1]["message"] == "test" and seen[0][2] == "Bearer t"
    assert seen[1][0] == "/phone/calls/PCA-1/owner-request"


async def test_call_desk_adapter_reads_and_flips_the_auto_answer_switch():
    from miva_contracts.call_audio import AutoAnswerChange
    from miva_mcp.adapters.call_desk import MivaWssCallDesk

    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path, json.loads(req.content) if req.content else None))
        body = seen[-1][2] or {"enabled": True}
        return httpx.Response(200, json={"enabled": body["enabled"], "by": body.get("by")})

    d = MivaWssCallDesk(Settings(_env_file=None), client=httpx.AsyncClient(base_url="http://wss",
                        transport=httpx.MockTransport(handler)))  # fmt: skip
    assert (await d.auto_answer()).enabled
    st = await d.set_auto_answer(AutoAnswerChange(enabled=False, by="asha"))
    assert not st.enabled and st.by == "asha"
    assert seen == [("GET", "/phone/controls/auto-answer", None),
                    ("POST", "/phone/controls/auto-answer", {"enabled": False, "by": "asha"})]  # fmt: skip


def test_the_rebinding_guard_lets_miva_containers_in_and_nothing_else():
    from miva_mcp.main import transport_security

    s = transport_security(Settings(_env_file=None))
    assert s is not None and s.enable_dns_rebinding_protection
    assert "host.docker.internal:*" in s.allowed_hosts and "localhost:*" in s.allowed_hosts
    assert not any("evil" in h or h == "*" for h in s.allowed_hosts)
    assert transport_security(Settings(_env_file=None, mcp_host="0.0.0.0")) is None
