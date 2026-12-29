"""The close desk: after a fix holds MIVA asks the SRE to close the incident or keep it under monitoring (no model)."""

import pytest
from miva_backend.orchestrator.controller import CloseRefused
from miva_contracts import IncidentStatus
from miva_contracts.console import CloseDecision, MivaCloseRequest
from miva_contracts.incident import ExecutionSection, StepRun, SummarySection, TicketSection

from .test_watcher import LIPSYNC, feed, lipsync_incident, make, system  # noqa: F401 - fixtures


async def mitigated(be, tickets, *, fixed_by_restart=True) -> tuple[str, str]:
    iid = await lipsync_incident(be)
    t = tickets.add("CH-04 A lip-sync", incident_id=iid)
    await be.store.put_section(iid, "ticket", TicketSection(ticket_id=t.id, system="simulated"), writer="ticket_desk")
    if fixed_by_restart:
        steps = [
            StepRun(n=1, action="Check the frame sync pod", tool="check_pod_status", tier="read_only", status="done"),
            StepRun(n=2, action="Restart the frame sync on side A", tool="restart_pod", tier="medium", status="done",
                    decided_by="alice"),
        ]  # fmt: skip
        await be.store.put_section(iid, "execution", ExecutionSection(status="done", steps=steps),
                                   writer="executor_agent")  # fmt: skip
    await be.watcher.tick()
    be.clock.advance(5)
    feed(be)  # fixed
    await be.watcher.tick()
    be.clock.advance(25)
    feed(be)
    await be.watcher.tick()
    return iid, t.id


async def test_a_fix_that_holds_goes_to_the_ticket_and_asks_the_sre(make, system):  # noqa: F811
    async with make() as be:
        iid, tid = await mitigated(be, system)
        st = await be.store.get(iid)
        items = await be.close_desk.items()
    assert st.status == IncidentStatus.MITIGATED and st.close_review.status == "pending"
    assert st.close_review.ticket_updated
    comment = next(c for t, c in system.comments if t == tid and "What was done" in c)
    assert "Restart the frame sync on side A" in comment and "approved by alice" in comment
    [item] = items
    assert item.incident_id == iid and item.status == "pending" and item.source == "incident"
    assert item.details.resolution == "Restart the frame sync on side A"
    assert item.details.what_worked == ["Restart the frame sync on side A"]
    assert any("approved by alice" in f for f in item.fix)


async def test_close_closes_the_incident_and_the_ticket_and_learns_the_edited_details(make, system):  # noqa: F811
    async with make() as be:
        iid, tid = await mitigated(be, system)
        [item] = await be.close_desk.items()
        edited = item.details.model_copy(update={"root_cause": "frame sync lost its reference"})
        out = await be.close_desk.decide(iid, CloseDecision(action="close", details=edited), "console:sre-1")
        st = await be.store.get(iid)
        left = await be.close_desk.items()
    assert out.action == "close" and out.status == "closed" and out.ticket_closed and out.learned
    assert st.status == IncidentStatus.CLOSED and st.closure.closed_by == "console:sre-1"
    assert st.closure.ticket_closed and system.tickets[tid].status == "closed"
    assert st.meeting_summary.status == "approved" and st.meeting_summary.source == "review"
    assert st.meeting_summary.approved.root_cause == "frame sync lost its reference"
    assert st.close_review.status == "closed" and left == []


async def test_monitor_keeps_it_open_and_watched_then_miva_closes_it_with_the_kept_edits(make, system):  # noqa: F811
    async with make() as be:
        iid, tid = await mitigated(be, system)
        [item] = await be.close_desk.items()
        edited = item.details.model_copy(update={"impact": "viewers saw lip-sync drift on CH-04 A"})
        out = await be.close_desk.decide(iid, CloseDecision(action="monitor", details=edited), "console:sre-1")
        st = await be.store.get(iid)
        [watched] = await be.close_desk.items()
        assert out.action == "monitor" and st.status == IncidentStatus.MITIGATED
        assert watched.status == "monitoring" and watched.decided_by == "console:sre-1"
        assert watched.details.impact == "viewers saw lip-sync drift on CH-04 A"
        assert system.tickets[tid].status == "open" and any("under monitoring" in c for _, c in system.comments)
        assert (await be.watcher.tick())["incidents"] == 1  # still watched
        done = await be.close_desk.close_by_miva(iid, MivaCloseRequest(requested_by="console:sre-1"))
        st = await be.store.get(iid)
    assert done.ticket_closed and st.status == IncidentStatus.CLOSED
    assert st.closure.closed_by == "console:sre-1 via MIVA"
    assert st.meeting_summary.approved.impact == "viewers saw lip-sync drift on CH-04 A"


async def test_a_relapse_withdraws_the_question_and_the_next_fix_asks_again(make, system):  # noqa: F811
    async with make() as be:
        iid, _ = await mitigated(be, system)
        be.clock.advance(10)
        feed(be, **LIPSYNC)  # the fault is back
        await be.watcher.tick()
        await be.controller.drain()
        st = await be.store.get(iid)
        assert st.close_review.status == "withdrawn" and await be.close_desk.items() == []
        with pytest.raises(CloseRefused):
            await be.close_desk.decide(iid, CloseDecision(action="close", details=st.close_review.draft), "sre")
        be.clock.advance(5)
        feed(be)
        await be.watcher.tick()
        be.clock.advance(25)
        feed(be)
        await be.watcher.tick()
        st = await be.store.get(iid)
    assert st.close_review.status == "pending" and st.close_review.reviews == 2


async def test_with_a_bridge_the_meeting_summary_is_reviewed_in_the_close_card(make, system):  # noqa: F811
    from miva_contracts.incident import IncidentSummary

    async with make() as be:
        iid, _ = await mitigated(be, system)
        draft = IncidentSummary(headline="CH-04 lip-sync fixed", what_happened="Frame sync restarted on the call.",
                                impact="lip-sync drift", resolution="restart")  # fmt: skip
        await be.store.put_section(iid, "meeting_summary", SummarySection(status="pending_review", source="model",
                                   draft=draft), writer="summarizer")  # fmt: skip
        [item] = await be.close_desk.items()
        assert item.source == "meeting" and item.details == draft
        assert iid in await be.close_desk.active()  # /sre/summaries leaves it to the close card
        out = await be.close_desk.decide(iid, CloseDecision(action="close", details=draft), "console:sre-1")
        st = await be.store.get(iid)
    assert out.learned and st.meeting_summary.status == "approved" and st.meeting_summary.source == "model"
    assert st.meeting_summary.reviewed_by == "console:sre-1"


async def test_no_close_while_miva_is_still_writing_the_meeting_summary(make, system):  # noqa: F811
    async with make() as be:
        iid, _ = await mitigated(be, system, fixed_by_restart=False)
        await be.store.put_section(iid, "meeting_summary", SummarySection(status="drafting"), writer="summarizer")
        [item] = await be.close_desk.items()
        with pytest.raises(CloseRefused, match="still writing"):
            await be.close_desk.decide(iid, CloseDecision(action="close", details=item.details), "console:sre-1")
        st = await be.store.get(iid)
    assert st.status == IncidentStatus.MITIGATED
    assert item.details.resolution == "The channel recovered; no action was run through MIVA."


async def test_closing_an_incident_anywhere_closes_its_ticket(make, system):  # noqa: F811
    async with make() as be:
        iid = await lipsync_incident(be)
        t = system.add("CH-04 A lip-sync", incident_id=iid)
        await be.store.put_section(iid, "ticket", TicketSection(ticket_id=t.id, system="simulated"),
                                   writer="ticket_desk")  # fmt: skip
        st = await be.controller.close(iid, "console:sre-1", "frame sync restarted")
    assert st.closure.ticket_closed and system.tickets[t.id].status == "closed"
    assert any("Resolution: frame sync restarted" in c for _, c in system.comments)


async def test_close_waits_while_miva_is_on_the_bridge_monitor_does_not(make, system):  # noqa: F811
    from miva_contracts.incident import BridgeRoster

    async with make() as be:
        iid, _ = await mitigated(be, system)
        await be.rosters.put(BridgeRoster(incident_id=iid, session_id="s1", participants=["Asha"], ts=be.clock()))
        [item] = await be.close_desk.items()
        assert item.on_bridge
        with pytest.raises(CloseRefused, match="still on the bridge"):
            await be.close_desk.decide(iid, CloseDecision(action="close", details=item.details), "console:sre-1")
        out = await be.close_desk.decide(iid, CloseDecision(action="monitor", details=item.details), "console:sre-1")
        await be.rosters.put(BridgeRoster(incident_id=iid, session_id="s1", ended=True, ts=be.clock()))
        [after] = await be.close_desk.items()
    assert out.action == "monitor" and not after.on_bridge


async def test_a_close_asked_on_the_bridge_puts_the_review_on_the_console_and_closes_nothing(make, system):  # noqa: F811
    """MCP request_close: someone in the call asks MIVA to close it before the watcher's hold time is up. The card
    opens on the SRE console; Monitor works at once, Close waits for the call to end (the meeting summary)."""
    from miva_contracts.console import CloseReviewRequest
    from miva_contracts.incident import BridgeRoster

    async with make() as be:
        iid = await lipsync_incident(be)
        await be.rosters.put(BridgeRoster(incident_id=iid, session_id="s1", participants=["Asha"], ts=be.clock()))
        req = CloseReviewRequest(requested_by="miva:meeting")
        out = await be.close_desk.request(iid, req)
        again = await be.close_desk.request(iid, req)
        st = await be.store.get(iid)
        [item] = await be.close_desk.items()
        with pytest.raises(CloseRefused, match="still on the bridge"):
            await be.close_desk.decide(iid, CloseDecision(action="close", details=item.details), "console:sre-1")
        mon = await be.close_desk.decide(iid, CloseDecision(action="monitor", details=item.details), "console:sre-1")
        unknown = await be.close_desk.request("INC-00000000", req)
    assert out.outcome == "opened" and out.on_bridge and "Close unlocks when the call ends" in out.detail
    assert again.outcome == "already_open" and st.status != IncidentStatus.CLOSED
    assert st.close_review.status == "pending" and item.on_bridge and item.incident_id == iid
    assert any("close asked on the bridge (miva:meeting)" in e.event for e in st.timeline)
    assert mon.action == "monitor" and unknown.outcome == "unknown"
