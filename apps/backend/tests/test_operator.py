"""Operator desk: voice report -> severity -> incident -> ticket (deduped), on-call pages, bridges, context, logs."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from miva_backend.main import create_app
from miva_backend.operator.reports import DETECTOR, report_to_signal
from miva_backend.testing import FakeJev, FakeTicketSystem, FakeTools, event, meeting_ok
from miva_backend.tickets.matcher import CrossEncoderMatcher, LexicalMatcher
from miva_contracts import ActionResult, Severity, Side
from miva_contracts.operator import BridgeRequest, ConsoleAlarm, OnCallPageRequest, OperatorReport


def report(**kw) -> OperatorReport:
    base = dict(
        channel="CH-04",
        side=Side.A,
        source_id="CH-04-A",
        symptom="black picture on the main output",
        started="about two minutes ago",
        on_air=True,
        viewer_impact="viewers see black",
        tried="checked the router, nothing changed",
        reported_by="console:seat-1",
        alarms=[ConsoleAlarm(source_id="CH-04-A", channel="CH-04", side=Side.A, kind="black", severity="critical")],
    )
    return OperatorReport(**(base | kw))


@pytest.fixture
def tickets():
    return FakeTicketSystem()


@pytest.fixture
def make(make_backend, tickets):
    def build(**kw):
        tools = FakeTools({"meeting_create": meeting_ok(), **tickets.results()})
        return make_backend(tools=tools, **({"matcher": LexicalMatcher(0.5)} | kw))

    return build


# ------------------------------------------------------------------ report -> signal
def test_report_becomes_a_signal_with_typed_facts_and_untrusted_evidence():
    s = report_to_signal(report())
    assert s.detector == DETECTOR and s.channel == "CH-04" and s.side == Side.A
    assert s.min_severity == Severity.SEV4, "the operator's words never set a floor; Jev rates them"
    assert s.facts["on_air"] is True and s.facts["reported_by"] == "console:seat-1"
    systems = [e.system for e in s.evidence]
    assert systems.count("operator") == 5 and systems[-1] == "console"


# ------------------------------------------------------------------ matcher
async def test_lexical_matcher_scores_the_same_issue_above_a_different_one():
    m = LexicalMatcher(0.5)
    same, other = await m.scores(
        "CH-04 side A: black picture on the main output",
        ["CH-04 side A: screen is blank on main output", "CH-04 side B: loudness too high on the backup"],
    )
    assert same >= 0.5 > other


async def test_cross_encoder_scores_pairs_and_falls_back_when_it_cannot_load():
    class Model:
        def predict(self, pairs):
            return [0.91 if "black" in b else 0.1 for _, b in pairs]

    ce = CrossEncoderMatcher("m", 0.6, LexicalMatcher(0.5), loader=lambda _id: Model())
    assert await ce.scores("CH-04 black", ["CH-04 black on A", "CH-04 loudness"]) == [0.91, 0.1]

    def boom(_id):
        raise ImportError("sentence_transformers not installed")

    broken = CrossEncoderMatcher("m", 0.6, LexicalMatcher(0.5), loader=boom)
    assert (await broken.scores("black screen", ["black screen"]))[0] == 1.0
    assert broken.active.name == "lexical" and broken.active.threshold == 0.5


# ------------------------------------------------------------------ desk
async def test_new_report_opens_an_incident_rates_it_and_raises_a_ticket(make, tickets):
    async with make() as be:
        out = await be.operator_desk.submit(report())
        await be.controller.drain()
        st = await be.store.get(out.incident_id)
    assert not out.merged and out.severity == Severity.SEV1, "Jev: on-air impact now"
    assert out.ticket_id == "T-1001" and not out.ticket_reused and out.related_tickets == []
    t = tickets.tickets["T-1001"]
    assert t.priority == "critical" and t.severity == Severity.SEV1 and t.channel == "CH-04"
    assert "Reported by console:seat-1" in t.description and "black (critical) on CH-04-A" in t.description
    assert st.ticket.ticket_id == "T-1001" and st.detection.rule_id == DETECTOR


async def test_open_ticket_for_the_same_issue_is_reused_not_duplicated(make, tickets):
    tickets.add("CH-04 side A: black picture on main output")
    async with make() as be:
        out = await be.operator_desk.submit(report())
        await be.controller.drain()
    assert out.ticket_reused and out.ticket_id == "T-1001" and out.match_score >= 0.5
    assert len(tickets.tickets) == 1, "no new ticket"
    assert tickets.comments and tickets.comments[0][0] == "T-1001", "the report is added to the existing ticket"


async def test_different_issue_on_the_same_channel_gets_a_new_ticket_linking_the_others(make, tickets):
    tickets.add("CH-04 side B: loudness too high on the backup")
    tickets.add("CH-04 subtitles missing", status="closed")
    tickets.add("CH-05 side A: black picture on main output", channel="CH-05")
    async with make() as be:
        out = await be.operator_desk.submit(report())
        await be.controller.drain()
    assert not out.ticket_reused and out.ticket_id == "T-1004"
    assert out.related_tickets == ["T-1001"], "only open tickets on the same channel are linked"
    assert tickets.tickets["T-1004"].related == ["T-1001"]


async def test_a_ticket_raised_for_this_incident_is_reused_without_the_matcher(make, tickets):
    async with make() as be:
        first = await be.operator_desk.submit(report())
        await be.controller.drain()
        second = await be.operator_desk.submit(report(symptom="sound is gone as well", side=Side.B))
        await be.controller.drain()
    assert second.merged and second.incident_id == first.incident_id
    assert second.ticket_id == first.ticket_id and second.ticket_reused
    assert len(tickets.tickets) == 1


async def test_ticket_failure_is_an_error_not_a_made_up_ticket(make_backend):
    async with make_backend(tools=FakeTools({}), matcher=LexicalMatcher()) as be:
        with pytest.raises(Exception, match="ticket_search"):
            await be.operator_desk.submit(report())
        await be.controller.drain()


async def test_triage_timeout_raises_the_ticket_without_severity(make):
    class SlowJev(FakeJev):
        async def ask(self, state, questions):
            await asyncio.sleep(1)
            return await super().ask(state, questions)

    async with make(jev=SlowJev()) as be:
        be.operator_desk.triage_wait_s = 0.05
        out = await be.operator_desk.submit(report())
        assert out.severity is None and out.ticket_id
        await be.controller.drain()


# ------------------------------------------------------------------ on-call
async def test_oncall_pages_the_owning_teams_primary_once_per_window(make, tickets):
    async with make() as be:
        none = await be.oncall.page(OnCallPageRequest(channel="CH-09", reason="odd", requested_by="seat"))
        assert none.paged and none.team.value == "playout_sre" and none.person == "Lena Fischer", "fallback team"
        await be.operator_desk.submit(report())
        await be.controller.drain()
        first = await be.oncall.page(OnCallPageRequest(channel="CH-04", reason="black on air", requested_by="seat"))
        again = await be.oncall.page(OnCallPageRequest(channel="CH-04", reason="still black", requested_by="seat"))
        be.clock.advance(be.cfg.operator.page_dedupe_s + 1)
        later = await be.oncall.page(OnCallPageRequest(channel="CH-04", reason="still black", requested_by="seat"))
    assert first.paged and first.incident_id and tickets.pages[1]["person"] == "lena@example.com"
    assert not again.paged and again.deduped and len(tickets.pages) == 3
    assert later.paged


# ------------------------------------------------------------------ bridge
async def test_bridge_needs_an_incident_and_is_never_doubled(make):
    async with make(jev=FakeJev({"redundancy_lost": 0.9})) as be:  # SEV3: no automatic bridge
        none = await be.operator_desk.open_bridge(BridgeRequest(channel="CH-04", requested_by="seat"))
        assert none.status == "no_incident"
        out = await be.operator_desk.submit(report(on_air=False, viewer_impact="none yet"))
        await be.controller.drain()
        made = await be.operator_desk.open_bridge(BridgeRequest(channel="CH-04", requested_by="seat"))
        await be.controller.drain()
        again = await be.operator_desk.open_bridge(BridgeRequest(channel="CH-04", requested_by="seat"))
        st = await be.store.get(out.incident_id)
    assert made.status == "ready" and made.meet_url, "the request waits for the real outcome"
    assert again.status == "exists" and again.meet_url
    assert st.bridge.status == "ready" and st.agents["meeting_manager"].status == "done"


async def test_bridge_failure_is_reported_not_promised(make_backend, tickets):
    calendar_off = ActionResult(ok=False, tool="meeting_create", error="Google Calendar is not set up")
    tools = FakeTools({"meeting_create": calendar_off, **tickets.results()})
    async with make_backend(tools=tools, jev=FakeJev({"redundancy_lost": 0.9}), matcher=LexicalMatcher(0.5)) as be:
        await be.operator_desk.submit(report(on_air=False, viewer_impact="none yet"))
        await be.controller.drain()
        failed = await be.operator_desk.open_bridge(BridgeRequest(channel="CH-04", requested_by="seat"))
        await be.controller.drain()
        retry = await be.operator_desk.open_bridge(BridgeRequest(channel="CH-04", requested_by="seat"))
    assert failed.status == "failed" and "Calendar is not set up" in failed.detail and failed.meet_url is None
    assert retry.status == "failed", "a failed bridge can be asked for again (it is not 'exists')"


async def test_bridge_still_working_is_creating(make, monkeypatch):
    async with make(jev=FakeJev({"redundancy_lost": 0.9})) as be:
        await be.operator_desk.submit(report(on_air=False, viewer_impact="none yet"))
        await be.controller.drain()
        gate = asyncio.Event()
        run = be.controller.meeting.run

        async def slow(incident_id, **_kw):
            await gate.wait()
            return await run(incident_id)

        monkeypatch.setattr(be.controller.meeting, "run", slow)
        be.operator_desk.bridge_wait_s = 0.05
        out = await be.operator_desk.open_bridge(BridgeRequest(channel="CH-04", requested_by="seat"))
        gate.set()
        await be.controller.drain()
        st = await be.store.get(out.incident_id)
    assert out.status == "creating" and st.bridge.status == "ready", "it carries on after the answer"


# ------------------------------------------------------------------ HTTP
def test_operator_routes(make, cfg):
    holder = {}

    def build():
        holder["be"] = make()
        return holder["be"]

    with TestClient(create_app(build, observability=False)) as client:
        be = holder["be"]
        be.window.add(event(be.clock, "playout", level="ERROR", health="down"))
        out = client.post("/operator/reports", json=report().model_dump(mode="json"))
        assert out.status_code == 200 and out.json()["ticket_id"] == "T-1001"
        ctx = client.get("/operator/voice-context", params={"channel": ["CH-04", "CH-05"]}).json()
        ch4 = ctx["channels"][0]
        assert ch4["open_incidents"][0]["ticket_id"] == "T-1001" and ch4["health"][0].startswith("playout A down")
        assert ctx["channels"][1]["open_incidents"] == []
        logs = client.get("/channels/CH-04/logs", params={"minutes": 5}).json()
        assert logs["lines"][0]["system"] == "playout"
        assert client.get("/channels/CH 04;x/logs").status_code == 422
        page = client.post("/operator/oncall", json={"channel": "CH-04", "reason": "black", "requested_by": "s"})
        assert page.json()["paged"]
        assert client.post("/operator/bridge", json={"channel": "CH-04", "requested_by": "s"}).json()["status"] in (
            "exists",
            "creating",
        )
        assert client.post("/operator/reports", json={"channel": "CH-04"}).status_code == 422


def test_operator_routes_need_the_service_token_when_set(make, cfg):
    from pydantic import SecretStr

    cfg.meet_bot_token = SecretStr("svc")
    with TestClient(create_app(make, observability=False)) as client:
        assert client.post("/operator/reports", json=report().model_dump(mode="json")).status_code == 401
        ok = client.get("/channels/CH-04/logs", headers={"Authorization": "Bearer svc"})
        assert ok.status_code == 200


async def test_a_ticket_about_the_other_side_is_never_the_same_issue(make, tickets):
    tickets.add("CH-04 side B: black picture on main output")
    async with make() as be:
        out = await be.operator_desk.submit(report())
        await be.controller.drain()
    assert not out.ticket_reused and out.related_tickets == ["T-1001"], "side A report: new ticket, B linked"


async def test_cross_encoder_weights_load_once_at_startup_not_per_ticket(make, tickets):
    loads = []

    class Model:
        def predict(self, pairs):
            return [0.9 for _ in pairs]

    def loader(model_id):
        loads.append(model_id)
        return Model()

    ce = CrossEncoderMatcher("m", 0.6, LexicalMatcher(0.5), loader=loader)
    tickets.add("CH-04 side A: black picture on main output")
    async with make(matcher=ce) as be:
        assert loads == ["m"], "loaded while the backend starts, before any ticket"
        for _ in range(3):
            await be.operator_desk.submit(report())
            await be.controller.drain()
    assert loads == ["m"], "never reloaded per ticket"


# ------------------------------------------------------------------ HITL: console approvals
class FakeGateway:
    def __init__(self, refuse=None):
        from miva_contracts import ActionResult

        self.approved, self.rejected, self.refuse = [], [], refuse
        self.result = ActionResult(ok=True, tool="restart_pod", output={"restarted": True})

    async def approve(self, approval):
        from miva_backend.clients.mcp_internal import ApprovalRefused

        if self.refuse:
            raise ApprovalRefused(self.refuse)
        self.approved.append(approval)
        return self.result

    async def reject(self, token, by):
        self.rejected.append((token, by))
        return True


def test_console_approval_is_relayed_with_the_seat_as_approver(make):
    gw = FakeGateway()
    holder = {}

    def build():
        holder["be"] = make(approvals=gw)
        return holder["be"]

    with TestClient(create_app(build, observability=False)) as client:
        out = client.post("/sre/approvals/tok-1", json={"approved": True}).json()
        assert out["ok"] and out["tool"] == "restart_pod"
        a = gw.approved[0]
        assert a.token == "tok-1" and a.speaker.role == "playout_sre" and a.speaker.trust == "high"
        assert a.speaker.speaker_id == "console:sre", "the approver is the console seat, never a model"
        out = client.post("/sre/approvals/tok-2", json={"approved": False}).json()
        assert out["status"] == "rejected" and gw.rejected == [("tok-2", "console:sre")]


def test_a_refused_approval_is_reported_not_run(make):
    holder = {}

    def build():
        holder["be"] = make(approvals=FakeGateway(refuse="token expired"))
        return holder["be"]

    with TestClient(create_app(build, observability=False)) as client:
        out = client.post("/sre/approvals/tok-1", json={"approved": True}).json()
    assert not out["ok"] and out["status"] == "refused" and "expired" in out["error"]
