"""The duplicate check: an alarm MIVA detects is new (incident + ticket), a duplicate (attached, the SRE may still
raise a ticket), or ambiguous (the SRE decides; a severity-based default when nobody answers)."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from miva_backend.main import create_app
from miva_backend.testing import FakeJev, FakeTicketSystem, FakeTools, meeting_ok
from miva_backend.tickets.matcher import LexicalMatcher
from miva_contracts import Side, Signal

SEV_NOULS = {"on_air_impact_now": 0.95}


def alarm(summary: str, rule: str = "probe_black", side: str | None = "A", on_air: bool = False, **kw) -> Signal:
    return Signal(detector=rule, channel="CH-04", side=Side(side) if side else None, summary=summary,
                  facts={"on_air": on_air}, **kw)  # fmt: skip


@pytest.fixture
def system():
    return FakeTicketSystem()


@pytest.fixture
def make(make_backend, cfg, system):
    cfg.triage.enabled = True

    def build(jev=None, **kw):
        tools = FakeTools({"meeting_create": meeting_ok(), **system.results()})
        return make_backend(tools=tools, matcher=LexicalMatcher(0.5), jev=jev or FakeJev(SEV_NOULS), **kw)

    return build


async def settle(be):
    await be.controller.drain()
    await be.triage.drain()


async def test_a_new_issue_opens_an_incident_raises_a_ticket_and_says_so(make, system):
    async with make() as be:
        out = await be.controller.on_detection(alarm("CH-04 side A: black detected on output"))
        await settle(be)
        [n] = await be.notices.store.recent()
        st = await be.store.get(out.incident_id)
    assert not out.merged and n.kind == "opened" and n.incident_id == out.incident_id and n.actions == ["dismiss"]
    assert st.ticket is not None and n.ticket_id == st.ticket.ticket_id and n.ticket_id in system.tickets
    assert "no open incident in scope" in n.reasons


async def test_the_same_alarm_repeating_is_attached_silently(make):
    async with make() as be:
        first = await be.controller.on_detection(alarm("CH-04 side A: black detected on output"))
        again = await be.controller.on_detection(alarm("CH-04 side A: black detected on output"))
        await settle(be)
        notices = await be.notices.store.recent()
        st = await be.store.get(first.incident_id)
    assert again.incident_id == first.incident_id and again.merged and len(notices) == 1
    assert st.detection.evidence_count == 2


async def test_a_duplicate_is_ignored_attached_and_repeats_fold_into_one_notice(make):
    async with make() as be:
        first = await be.controller.on_detection(alarm("CH-04 side A: black detected on output"))
        dup = await be.controller.on_detection(alarm("CH-04 side A: black detected on the output", rule="pl_black"))
        be.clock.advance(30)
        await be.controller.on_detection(alarm("CH-04 side A: black detected on the output", rule="pl_black"))
        await settle(be)
        ignored = [n for n in await be.notices.store.recent() if n.kind == "ignored"]
        st = await be.store.get(first.incident_id)
    assert dup.incident_id == first.incident_id and dup.merged
    [n] = ignored
    assert n.match.incident_id == first.incident_id and n.match.source == "cross_encoder" and n.count == 2
    assert n.actions == ["raise_ticket", "dismiss"] and n.confidence >= 0.85
    assert st.detection.evidence_count == 3 and "pl_black" in st.detection.related_rules  # the first + 2 attached
    assert any("attached as a duplicate" in e.event for e in st.timeline)


async def test_the_sre_can_overrule_a_duplicate_and_raise_the_ticket(make, system):
    async with make() as be:
        await be.controller.on_detection(alarm("CH-04 side A: black detected on output"))
        await be.controller.on_detection(alarm("CH-04 side A: black detected on the output", rule="pl_black"))
        await settle(be)
        [n] = [x for x in await be.notices.store.recent() if x.kind == "ignored"]
        done = await be.triage.decide(n.id, "raise_ticket", "console:sre-1")
        await settle(be)
        opened = [x for x in await be.notices.store.recent() if x.kind == "opened"]
        new_id = done.outcome.split()[-1]
        st = await be.store.get(new_id)
    assert done.status == "resolved" and done.decided_by == "console:sre-1" and done.decision == "raise_ticket"
    assert st is not None and st.ticket is not None and len(system.tickets) == 2
    assert any("not a duplicate" in r for x in opened for r in x.reasons)


async def test_a_clearly_different_problem_is_a_new_incident(make):
    async with make() as be:
        a = await be.controller.on_detection(alarm("CH-04 side A: black detected on output"))
        b = await be.controller.on_detection(alarm("CH-04 side A: programme audio muted at the processor",
                                                   rule="audio_mute"))  # fmt: skip
        await settle(be)
    assert b.incident_id and b.incident_id != a.incident_id and not b.merged


async def test_jev_settles_the_uncertain_band(make):
    jev = FakeJev({**SEV_NOULS, "same_problem": 0.92, "new_symptom": 0.05})
    async with make(jev=jev) as be:
        a = await be.controller.on_detection(alarm("CH-04 side A: black picture detected"))
        b = await be.controller.on_detection(alarm("CH-04 side A: black detected, audio silent", rule="pl_black"))
        await settle(be)
        [n] = [x for x in await be.notices.store.recent() if x.kind == "ignored"]
    assert b.incident_id == a.incident_id and n.match.source == "jev" and n.confidence == pytest.approx(0.92)
    asked = [q for _, q in jev.requests if "same_problem" in q]
    assert asked and set(asked[0]) == {"same_problem", "new_symptom"}


async def test_unsettled_asks_the_sre_and_folds_repeats(make):
    jev = FakeJev({**SEV_NOULS, "same_problem": 0.5, "new_symptom": 0.5})
    async with make(jev=jev) as be:
        await be.controller.on_detection(alarm("CH-04 side A: black picture detected"))
        q = await be.controller.on_detection(alarm("CH-04 side A: black detected, audio silent", rule="pl_black"))
        again = await be.controller.on_detection(alarm("CH-04 side A: black detected, audio silent", rule="pl_black"))
        [n] = [x for x in await be.notices.store.recent() if x.kind == "ambiguous"]
        same = await be.triage.decide(n.id, "same", "console:sre-1")
    assert q.incident_id is None and again.notice_id == n.id and n.count == 2
    assert n.actions == ["same", "new"] and n.default_action == "same"  # off air: attach by default
    assert same.outcome.startswith("attached to INC-")


async def test_on_air_and_unanswered_opens_provisionally_without_a_second_bridge(make):
    jev = FakeJev({**SEV_NOULS, "same_problem": 0.5, "new_symptom": 0.5})
    async with make(jev=jev) as be:
        first = await be.controller.on_detection(alarm("CH-04 side A: black picture detected", on_air=True))
        await settle(be)
        q = await be.controller.on_detection(alarm("CH-04 side A: black detected, audio silent", rule="pl_black",
                                                   on_air=True))  # fmt: skip
        [n] = [x for x in await be.notices.store.recent() if x.kind == "ambiguous"]
        assert n.default_action == "new" and n.default_at - n.created_at == timedelta(seconds=90)
        assert await be.triage.apply_defaults() == 0  # not yet
        be.clock.advance(91)
        assert await be.triage.apply_defaults() == 1
        await settle(be)
        [opened] = [x for x in await be.notices.store.recent() if x.kind == "opened" and x.actions != ["dismiss"]]
        prov = await be.store.get(opened.incident_id)
        assert prov.bridge is None and "meeting_manager" not in prov.agents  # held back
        confirmed = await be.triage.decide(opened.id, "new", "console:sre-1")
        await settle(be)
        prov = await be.store.get(opened.incident_id)
        meetings = [c for c in be.meeting.tools.calls if c[0] == "meeting_create"]
    assert q.incident_id is None and opened.incident_id != first.incident_id
    assert opened.actions == ["new", "same", "dismiss"] and "bridge and on-call call starting" in confirmed.outcome
    assert prov.bridge is not None and len(meetings) == 2  # the first incident's bridge, then this one's


async def test_a_provisional_incident_can_be_merged_back(make):
    jev = FakeJev({**SEV_NOULS, "same_problem": 0.5, "new_symptom": 0.5})
    async with make(jev=jev) as be:
        first = await be.controller.on_detection(alarm("CH-04 side A: black picture detected", on_air=True))
        await be.controller.on_detection(alarm("CH-04 side A: black detected, audio silent", rule="pl_black",
                                               on_air=True))  # fmt: skip
        be.clock.advance(91)
        await be.triage.apply_defaults()
        await settle(be)
        [opened] = [x for x in await be.notices.store.recent() if x.kind == "opened" and x.actions != ["dismiss"]]
        await be.triage.decide(opened.id, "same", "console:sre-1")
        prov = await be.store.get(opened.incident_id)
        target = await be.store.get(first.incident_id)
    assert prov.status.value == "closed" and "duplicate of" in prov.closure.resolution_note
    assert not prov.closure.learned and "pl_black" in target.detection.related_rules


async def test_another_side_or_a_closed_ticket_is_not_a_match(make, system):
    async with make() as be:
        a = await be.controller.on_detection(alarm("CH-04 side A: black detected on output"))
        b = await be.controller.on_detection(alarm("CH-04 side B: black detected on output", rule="pl_black", side="B"))
        await settle(be)
        st = await be.store.get(a.incident_id)
        system.tickets[st.ticket.ticket_id] = system.tickets[st.ticket.ticket_id].model_copy(
            update={"status": "closed"}
        )
        c = await be.controller.on_detection(alarm("CH-04 side A: black detected on the output", rule="probe2"))
        await settle(be)
        notes = [x for x in await be.notices.store.recent() if x.incident_id == c.incident_id]
    assert b.incident_id != a.incident_id  # side B is another path
    assert c.incident_id not in (a.incident_id, b.incident_id)
    assert any("is closed" in r for n in notes for r in n.reasons)


async def test_both_sides_of_a_degraded_channel_are_one_incident_and_one_bridge(make):
    """pod-crash-both: side A goes down (backup degraded), then side B, the backup itself. One outage: the side-B
    alarm is attached in code (no text matcher), the incident covers both paths, and only one bridge opens."""
    from miva_contracts.incident import Situation

    async with make() as be:
        a = await be.controller.on_detection(alarm("CH-04 off air", rule="channel_off_air", on_air=True))
        await settle(be)
        sit = Situation(status="localised", channel="CH-04", side=Side.A, suspected_component="playout-ch04-a",
                        affected_paths=["path-ch-04-a"], redundancy="backup_degraded", confident=True,
                        confidence=0.85)  # fmt: skip
        await be.store.put_section(a.incident_id, "situation", sit, writer="correlator")
        b = await be.controller.on_detection(
            alarm("CH-04 side B: error burst on playout", rule="error_burst", side="B", on_air=True)
        )
        await settle(be)
        notes = [n for n in await be.notices.store.recent() if n.kind != "opened"]
        meetings = [c for c in be.meeting.tools.calls if c[0] == "meeting_create"]
        open_ids = {s.incident_id for s in await be.store.list_recent(20) if s.status.value != "closed"}
    assert b.incident_id == a.incident_id and b.merged
    assert open_ids == {a.incident_id} and len(meetings) == 1
    assert any("degraded backup" in r for n in notes for r in n.reasons)


async def test_decisions_are_checked(make):
    from miva_backend.triage.desk import TriageError

    async with make() as be:
        await be.controller.on_detection(alarm("CH-04 side A: black detected on output"))
        [n] = await be.notices.store.recent()
        with pytest.raises(TriageError, match="not an option"):
            await be.triage.decide(n.id, "raise_ticket", "console:sre-1")
        await be.triage.decide(n.id, "dismiss", "console:sre-1")
        with pytest.raises(TriageError, match="already resolved"):
            await be.triage.decide(n.id, "dismiss", "console:sre-1")


def test_the_console_routes(make):
    with TestClient(create_app(lambda: make(), observability=False)) as c:
        r = c.get("/sre/triage")
        assert r.status_code == 200 and r.json() == []
        assert c.post("/sre/triage/TRI-nope", json={"action": "dismiss"}).status_code == 409
        assert c.post("/sre/triage/TRI-nope", json={"action": "explode"}).status_code == 422


# ------------------------------------------------------------------ dismiss all, revert, the person's history
async def test_dismiss_all_keeps_what_miva_decided(make):
    jev = FakeJev({**SEV_NOULS, "same_problem": 0.5, "new_symptom": 0.5})
    async with make(jev=jev) as be:
        first = await be.controller.on_detection(alarm("CH-04 side A: black picture detected"))
        await settle(be)
        await be.controller.on_detection(alarm("CH-04 side A: black detected, audio silent", rule="pl_black"))
        decided, skipped = await be.triage.dismiss_all("console:sre-1")
        await settle(be)
        left = [n for n in await be.notices.store.recent() if n.status == "open"]
    by_kind = {n.kind: n for n in decided}
    assert by_kind["opened"].decision == "dismiss"  # the new incident stands
    assert by_kind["ambiguous"].decision == "same"  # its default (off air: same issue)
    assert by_kind["ambiguous"].outcome == f"attached to {first.incident_id}"
    assert skipped == [] and left == []


async def test_a_dismissed_notice_is_opened_again_by_revert_and_only_once(make):
    from miva_backend.triage.desk import TriageError

    async with make() as be:
        await be.controller.on_detection(alarm("CH-04 side A: black detected on output"))
        [n] = await be.notices.store.recent()
        await be.triage.decide(n.id, "dismiss", "console:sre-1")
        back = await be.triage.revert(n.id, "console:sre-1")
        assert back.status == "open" and back.decision is None and back.reverted_by == "console:sre-1"
        await be.triage.decide(n.id, "dismiss", "console:sre-1")
        with pytest.raises(TriageError, match="ask MIVA"):
            await be.triage.revert(n.id, "console:sre-1")


async def test_reverting_same_issue_opens_the_alarm_as_a_new_incident_and_back(make, system):
    jev = FakeJev({**SEV_NOULS, "same_problem": 0.5, "new_symptom": 0.5})
    async with make(jev=jev) as be:
        first = await be.controller.on_detection(alarm("CH-04 side A: black picture detected"))
        await be.controller.on_detection(alarm("CH-04 side A: black detected, audio silent", rule="pl_black"))
        [n] = [x for x in await be.notices.store.recent() if x.kind == "ambiguous"]
        await be.triage.decide(n.id, "same", "console:sre-1")
        undone = await be.triage.revert(n.id, "console:sre-1")
        await settle(be)
        new = await be.store.get(undone.incident_id)
    assert undone.decision == "new" and undone.incident_id != first.incident_id and new is not None
    assert "reverted to a new issue" in undone.outcome and new.ticket is not None


async def test_reverting_new_issue_merges_it_back(make):
    jev = FakeJev({**SEV_NOULS, "same_problem": 0.5, "new_symptom": 0.5})
    async with make(jev=jev) as be:
        first = await be.controller.on_detection(alarm("CH-04 side A: black picture detected"))
        await be.controller.on_detection(alarm("CH-04 side A: black detected, audio silent", rule="pl_black"))
        [n] = [x for x in await be.notices.store.recent() if x.kind == "ambiguous"]
        opened = await be.triage.decide(n.id, "new", "console:sre-1")
        await settle(be)
        undone = await be.triage.revert(n.id, "console:sre-1")
        gone = await be.store.get(opened.incident_id)
    assert undone.decision == "same" and f"into {first.incident_id}" in undone.outcome
    assert gone.status.value == "closed"


def test_dismiss_all_revert_and_history_routes(make):
    with TestClient(create_app(lambda: make(), observability=False)) as c:
        be = c.app.state.backend
        c.portal.call(be.controller.on_detection, alarm("CH-04 side A: black detected on output"))
        c.portal.call(be.triage.drain)
        r = c.post("/sre/triage/dismiss-all")
        assert r.status_code == 200 and len(r.json()["decided"]) == 1
        notice_id = r.json()["decided"][0]["id"]
        [h] = c.get("/me/history").json()
        assert h["via"] == "dismiss_all" and h["notice_id"] == notice_id and h["revertible"] is True
        assert c.post(f"/sre/triage/{notice_id}/revert").status_code == 200
        hist = c.get("/me/history").json()
        assert [x["kind"] for x in hist] == ["triage_revert", "triage_decision"]
        assert hist[1]["reverted_at"] and hist[1]["revertible"] is False
        assert c.post(f"/sre/triage/{notice_id}/revert").status_code == 409  # it is open again: nothing to undo


def test_the_other_side_joining_keeps_the_first_localisation_and_adds_its_path():
    from miva_backend.orchestrator.controller import both_sides
    from miva_contracts.incident import Situation

    a = Situation(status="localised", channel="CH-04", side=Side.A, suspected_component="playout-ch04-a",
                  affected_paths=["path-ch-04-a"], redundancy="backup_degraded")  # fmt: skip
    b = a.model_copy(
        update={"side": Side.B, "suspected_component": "playout-ch04-b", "affected_paths": ["path-ch-04-b"]}
    )
    merged = both_sides(a, b)
    assert merged.suspected_component == "playout-ch04-a" and merged.side == Side.A
    assert merged.affected_paths == ["path-ch-04-a", "path-ch-04-b"]
    assert both_sides(a, a) == a and both_sides(None, b) == b
