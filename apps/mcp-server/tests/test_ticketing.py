"""Ticketing adapters: simulated store, Jira Cloud and ServiceNow (mocked HTTP): exact requests out, `Ticket` back."""

import json

import httpx
import pytest
from miva_config import Settings
from miva_contracts.tickets import TicketDraft, TicketQuery
from miva_mcp.adapters.ticketing import JiraTicketing, ServiceNowTicketing, SimulatedTicketing, build_ticketing
from miva_mcp.adapters.ticketing.http import TicketSystemError
from miva_mcp.adapters.ticketing.jira import adf, adf_text

DRAFT = TicketDraft(
    title="CH-04 black on A",
    description="Operator: black since 14:02",
    channel="CH-04",
    priority="critical",
    severity="SEV1",
    incident_id="INC-7",
    related=["T-1"],
)


def _client(handler, base):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=base)


async def test_simulated_store_persists_and_numbers_tickets(tmp_path):
    path = tmp_path / "t.jsonl"
    store = SimulatedTicketing(path)
    a = await store.create_ticket(DRAFT)
    b = await store.create_ticket(DRAFT.model_copy(update={"channel": "CH-05"}))
    await store.update_ticket(a.id, "fixed by switching to B", "resolved")
    again = SimulatedTicketing(path)
    assert (a.id, b.id) == ("T-1001", "T-1002")
    assert [x.id for x in await again.search_tickets(TicketQuery(channel="CH-05"))] == ["T-1002"]
    assert await again.search_tickets(TicketQuery(channel="CH-04")) == [], "resolved is not open"
    closed = await again.search_tickets(TicketQuery(channel="CH-04", open_only=False))
    assert "switching to B" in closed[0].description and (await again.create_ticket(DRAFT)).id == "T-1003"


def test_adf_round_trip():
    assert adf_text(adf("line one\nline two")).splitlines() == ["line one", "line two"]


def _jira_cfg(**kw):
    return Settings(
        _env_file=None,
        jira_api_token="tok",
        ticketing={"system": "jira", "jira_url": "https://jira.test", "jira_email": "bot@example.com", **kw},
    )


async def test_jira_creates_links_and_reads_back_with_labels():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        if req.method == "POST" and req.url.path == "/rest/api/3/issue":
            return httpx.Response(201, json={"id": "1", "key": "OPS-17"})
        if req.url.path == "/rest/api/3/issueLink":
            return httpx.Response(201)
        fields = json.loads(seen[0].content)["fields"]
        fields |= {"status": {"statusCategory": {"key": "new"}}, "created": "2026-11-30T10:00:00.000+0000"}
        return httpx.Response(200, json={"key": "OPS-17", "fields": fields})

    jira = JiraTicketing(_jira_cfg(), client=_client(handler, "https://jira.test"))
    t = await jira.create_ticket(DRAFT)
    body = json.loads(seen[0].content)["fields"]
    assert body["project"] == {"key": "OPS"} and body["issuetype"] == {"name": "Task"}
    assert {"miva-channel-CH-04", "miva-incident-INC-7", "miva-sev-SEV1", "miva-priority-critical"} <= set(
        body["labels"]
    )
    assert json.loads(seen[1].content)["outwardIssue"] == {"key": "T-1"}
    assert (t.id, t.channel, t.priority, t.severity, t.incident_id, t.status) == (
        "OPS-17",
        "CH-04",
        "critical",
        "SEV1",
        "INC-7",
        "open",
    )
    assert t.url == "https://jira.test/browse/OPS-17" and "Related tickets: T-1" in t.description


async def test_jira_search_builds_jql_for_open_tickets_on_a_channel():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"issues": []})

    jira = JiraTicketing(_jira_cfg(), client=_client(handler, "https://jira.test"))
    assert await jira.search_tickets(TicketQuery(channel="CH-04")) == []
    jql = seen[0].url.params["jql"]
    assert seen[0].url.path == "/rest/api/3/search/jql"
    assert 'labels = "miva-channel-CH-04"' in jql and "statusCategory != Done" in jql


async def test_jira_close_uses_a_done_transition_and_errors_hide_secrets():
    def handler(req):
        if req.url.path.endswith("/transitions") and req.method == "GET":
            return httpx.Response(200, json={"transitions": [{"id": "31", "to": {"statusCategory": {"key": "done"}}}]})
        if req.url.path.endswith("/transitions"):
            assert json.loads(req.content) == {"transition": {"id": "31"}}
            return httpx.Response(204)
        if req.url.path.endswith("/comment"):
            return httpx.Response(201, json={})
        return httpx.Response(200, json={"key": "OPS-1", "fields": {"status": {"statusCategory": {"key": "done"}}}})

    jira = JiraTicketing(_jira_cfg(), client=_client(handler, "https://jira.test"))
    assert (await jira.update_ticket("OPS-1", "done", "closed")).status == "closed"
    bad = JiraTicketing(_jira_cfg(), client=_client(lambda r: httpx.Response(401), "https://jira.test"))
    with pytest.raises(TicketSystemError, match="401: check the credentials") as e:
        await bad.search_tickets(TicketQuery())
    assert "tok" not in str(e.value)


def test_real_systems_need_their_settings():
    with pytest.raises(RuntimeError, match="JIRA_API_TOKEN"):
        JiraTicketing(Settings(_env_file=None, ticketing={"system": "jira"}))
    with pytest.raises(RuntimeError, match="SERVICENOW_PASSWORD"):
        ServiceNowTicketing(Settings(_env_file=None, ticketing={"system": "servicenow"}))
    assert isinstance(
        build_ticketing(Settings(_env_file=None, ticketing={"simulated_path": "/dev/null"})), SimulatedTicketing
    )


def _sn_cfg():
    return Settings(
        _env_file=None,
        servicenow_password="pw",
        ticketing={"system": "servicenow", "servicenow_url": "https://sn.test", "servicenow_user": "miva"},
    )


SN_RECORD = {
    "sys_id": "abc",
    "number": "INC0010042",
    "short_description": "[CH-04] CH-04 black on A",
    "description": "Operator: black",
    "active": "true",
    "state": "1",
    "impact": "1",
    "urgency": "1",
    "correlation_id": "INC-7",
    "sys_created_on": "2026-11-30 10:00:00",
}


async def test_servicenow_create_maps_priority_channel_and_correlation():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(201, json={"result": SN_RECORD})

    sn = ServiceNowTicketing(_sn_cfg(), client=_client(handler, "https://sn.test"))
    t = await sn.create_ticket(DRAFT)
    body = json.loads(seen[0].content)
    assert seen[0].url.path == "/api/now/table/incident"
    assert body["short_description"] == "[CH-04] CH-04 black on A" and (body["impact"], body["urgency"]) == ("1", "1")
    assert body["correlation_id"] == "INC-7" and "T-1" in body["work_notes"]
    assert (t.id, t.channel, t.title, t.priority, t.status) == (
        "INC0010042",
        "CH-04",
        "CH-04 black on A",
        "critical",
        "open",
    )


async def test_servicenow_search_and_resolve():
    seen = []

    def handler(req):
        seen.append(req)
        if req.method == "PATCH":
            return httpx.Response(200, json={"result": SN_RECORD | {"active": "false", "state": "6"}})
        return httpx.Response(200, json={"result": [SN_RECORD]})

    sn = ServiceNowTicketing(_sn_cfg(), client=_client(handler, "https://sn.test"))
    found = await sn.search_tickets(TicketQuery(channel="CH-04"))
    assert found[0].id == "INC0010042"
    assert "active=true^short_descriptionSTARTSWITH[CH-04]" in seen[0].url.params["sysparm_query"]
    t = await sn.update_ticket("INC0010042", "switched to B", "resolved")
    assert t.status == "resolved" and seen[-1].url.path == "/api/now/table/incident/abc"
    assert json.loads(seen[-1].content) == {"work_notes": "switched to B", "state": "6", "close_notes": "switched to B"}
