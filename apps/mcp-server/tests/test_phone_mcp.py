"""miva-phone-mcp: the paired phone's tools on their own MCP endpoint, behind the shared dispatcher.
Guardrail tests: never skip or weaken them. Numbers here are fictional."""

import json
from datetime import UTC, datetime

import httpx
import pytest
from mcp import Client
from miva_config import Settings
from miva_contracts import Approval, Speaker, SpeakerTrust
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
         p.RECENT_EVENTS, p.RELAY_STATUS}  # fmt: skip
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


@pytest.fixture
def handset():
    return FakeHandset()


@pytest.fixture
def app(handset):
    return create_app(Settings(_env_file=None), observability=False, adapters=MivaAdapters(handset=handset))


async def _call(app, tool, args=None):
    async with Client(app.state.phone_mcp_servers["sre"]) as c:
        res = await c.call_tool(tool, {"incident_id": "console:s1", **(args or {})})
    return res, (json.loads(res.content[0].text) if not res.is_error else None)


# ----------------------------------------------------------------------------------------------- policy


def test_every_phone_tool_has_a_tier_and_every_call_action_needs_a_person():
    policy = PolicyEngine.from_dir(POLICY_DIR)
    for tool in PHONE_TOOLS:
        assert policy.evaluate(tool).allowed, f"{tool} needs an actions.yaml entry"
    for tool in READS:
        assert policy.evaluate(tool).tier == "read_only", tool
    for tool in CALL_ACTIONS:
        d = policy.evaluate(tool)
        assert d.needs_approval and set(d.approver_roles) == {"playout_sre", "shift_lead"}, tool


def test_only_the_sre_agent_is_granted_the_phone():
    access = ToolAccess.from_dir(POLICY_DIR)
    assert access.tools_for("sre") >= PHONE_TOOLS
    for agent in access.agents:
        if agent != "sre":
            assert not access.tools_for(agent) & PHONE_TOOLS, agent
    assert not access.check("operator", p.DIAL_NUMBER).allowed


async def test_miva_phone_mcp_is_its_own_endpoint_with_exactly_the_phone_tools(app):
    assert set(app.state.phone_mcp_servers) == {"sre"}
    async with Client(app.state.phone_mcp_servers["sre"]) as c:
        assert c.server_info.name == SERVER_NAME and "approval" in (c.instructions or "")
        tools = {x.name: x for x in (await c.list_tools()).tools}
    assert set(tools) == PHONE_TOOLS
    assert all("incident_id" in x.input_schema["required"] for x in tools.values())
    async with Client(app.state.mcp_servers["sre"]) as c:
        main = {x.name for x in (await c.list_tools()).tools}
    assert not main & PHONE_TOOLS, "the main SRE endpoint does not carry the phone tools"


# ----------------------------------------------------------------------------------------------- calls


async def test_reads_run_at_once_and_keypad_digits_never_come_back(app):
    _, out = await _call(app, p.PHONE_STATUS)
    assert out["ok"] and out["output"]["bluetooth"]["telephony"] is True
    _, out = await _call(app, p.LIST_CALLS)
    assert out["output"]["calls"][0]["id"] == "call1"
    _, out = await _call(app, p.RECENT_EVENTS, {"type": "call."})
    data = out["output"]["events"][0]["data"]
    assert "digits" not in data and data["keys"] == 5
    _, out = await _call(app, p.LAST_CALLED)
    assert out["ok"] and out["output"] == {"last": None}


async def test_a_dial_waits_for_approval_with_a_masked_readback_then_runs_once(app, handset):
    _, out = await _call(app, p.DIAL_NUMBER, {"number": "+91 98450 00001"})
    assert out["status"] == "pending_approval" and handset.calls_made == []
    readback = out["pending"]["readback"]
    assert "98450" not in readback.replace(" ", "") and "001" in readback, readback
    done = await app.state.dispatcher.approve(Approval(token=out["pending"]["token"], speaker=SRE, approved=True))
    assert done.ok and handset.calls_made == [("dial", "+919845000001")], "the cleaned, dialable form is dialled"


async def test_a_number_outside_india_never_becomes_a_request(app, handset):
    for bad in ("+44 7700 900123", "+1 555 0100", "99999"):
        res, _ = await _call(app, p.DIAL_NUMBER, {"number": bad})
        assert res.is_error, bad
    assert handset.calls_made == []
    assert not any(e["event"] == "request" for e in app.state.dispatcher.audit.entries)


async def test_tones_readback_counts_keys_and_never_shows_them(app):
    _, out = await _call(app, p.SEND_TONES, {"tones": "4321#"})
    assert out["status"] == "pending_approval" and "4321" not in out["pending"]["readback"]
    res, _ = await _call(app, p.SEND_TONES, {"tones": "1; rm"})
    assert res.is_error


async def test_kill_switch_stops_phone_actions_but_not_reads(app, handset):
    app.state.dispatcher.actions_enabled = False
    _, out = await _call(app, p.HANG_UP_ALL)
    assert out["status"] == "denied" and "kill switch" in out["error"]
    _, out = await _call(app, p.PHONE_STATUS)
    assert out["ok"]
    assert handset.calls_made == []


async def test_no_handset_configured_is_a_tool_error_not_a_crash():
    app = create_app(Settings(_env_file=None), observability=False, adapters=MivaAdapters())
    _, out = await _call(app, p.PHONE_STATUS)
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
    _, out = await _call(app, p.DIAL_NUMBER, {"number": "121"})
    assert out["status"] == "pending_approval" and out["pending"]["readback"] == "Dial 121 from the phone?"
    for code in ("112", "100", "108"):
        res, _ = await _call(app, p.DIAL_NUMBER, {"number": code})
        assert res.is_error, code
    assert handset.calls_made == []
