"""Scribe agent: after the summary is approved, it drafts a runbook, an alert rule change (through the rule editor,
pending approval) and a routing change. Drafts only; code decides what is kept."""

from __future__ import annotations

import pytest
from miva_backend.agents.scribe_agent import NotReviewed, ScribeAgent, ScribeDraft, ScribeRouting, ScribeStep
from miva_backend.agents.summarizer import Summarizer
from miva_backend.state.store import MemoryStateStore, SectionOwnershipError
from miva_backend.testing import FakeLLM, transcript
from miva_contracts.incident import IncidentSummary, ScribeSection

from .test_agents import POLICY, incident
from .test_learning import controller, summary

TOOLS = frozenset({"get_source_feed_health", "switch_source_input", "query_logs"})


class Rules:
    def __init__(self, error: Exception | None = None) -> None:
        self.asked: list[tuple[str, str]] = []
        self.error = error

    async def propose(self, text: str, requested_by: str):
        self.asked.append((text, requested_by))
        if self.error:
            raise self.error

        class P:
            id = "RCP-1234abcd"

        return P()


async def reviewed(store) -> str:
    inc = await incident(store)
    s = Summarizer(store, FakeLLM({IncidentSummary: summary()}))
    await s.run(transcript(inc))
    await s.approve(inc, summary(), "console:sre-1")
    return inc


def draft(**kw) -> ScribeDraft:
    return ScribeDraft(
        **{
            "runbook_title": "CH-04 contribution feed lost on one side",
            "symptoms": ["black on air", "feed health shows no input"],
            "steps": [
                ScribeStep(
                    action="Check feed health on the failed side", tool="get_source_feed_health", check="no input on A"
                ),  # fmt: skip
                ScribeStep(action="Switch to the healthy side", tool="switch_source_input", check="picture back"),
                ScribeStep(action="Reboot the router", tool="reboot_router"),  # not a MIVA tool
            ],
            "alert_rule_change": "Raise source_feed_loss after 2 s of no input instead of 4 s",
            "routing_change": ScribeRouting(proposed_domain="playout", reason="the encoder was at fault"),
        }
        | kw
    )


async def test_drafts_a_checked_runbook_a_pending_rule_change_and_a_routing_note():
    store, rules = MemoryStateStore(), Rules()
    inc = await reviewed(store)
    out = await ScribeAgent(store, FakeLLM({ScribeDraft: draft()}), POLICY, tools=TOOLS, rules=rules).run(inc)
    assert out.status == "ready" and out.source == "model" and out.requested_by == "console:sre-1"
    rb = out.runbook
    assert [s.tool for s in rb.steps] == ["get_source_feed_health", "switch_source_input", None]
    assert rb.rule_id == "source_feed_loss" and rb.fault_domain.value == "source" and rb.source_incident == inc
    assert any("reboot_router" in p for p in out.problems)  # dropped by code, and said so
    assert out.rule_proposal_id == "RCP-1234abcd"
    assert rules.asked == [("Raise source_feed_loss after 2 s of no input instead of 4 s", "scribe for console:sre-1")]
    rc = out.routing_change
    assert (rc.current_domain.value, rc.proposed_domain.value, rc.proposed_team.value) == ("source", "playout",
                                                                                          "playout_sre")  # fmt: skip
    assert (await store.get(inc)).scribe == out


async def test_nothing_is_drafted_from_an_unreviewed_incident():
    store = MemoryStateStore()
    inc = await incident(store)
    with pytest.raises(NotReviewed):
        await ScribeAgent(store, FakeLLM({ScribeDraft: draft()}), POLICY, tools=TOOLS).run(inc)


async def test_without_a_model_the_runbook_is_what_worked_and_no_rule_or_routing_is_drafted():
    store, rules = MemoryStateStore(), Rules()
    inc = await reviewed(store)
    out = await ScribeAgent(store, None, POLICY, tools=TOOLS, rules=rules).run(inc)
    assert out.source == "template" and rules.asked == [] and out.routing_change is None
    assert [s.action for s in out.runbook.steps] == summary().what_worked


async def test_a_routing_change_to_the_same_domain_and_a_failing_rule_editor_are_not_drafts():
    store = MemoryStateStore()
    inc = await reviewed(store)
    llm = FakeLLM({ScribeDraft: draft(routing_change=ScribeRouting(proposed_domain="source", reason="same"))})
    out = await ScribeAgent(store, llm, POLICY, tools=TOOLS, rules=Rules(RuntimeError("no model"))).run(inc)
    assert out.routing_change is None and out.rule_proposal_id is None
    assert any("alert rule change not drafted" in p for p in out.problems)


async def test_the_summary_and_timeline_reach_the_model_fenced_and_links_are_scrubbed():
    store = MemoryStateStore()
    inc = await reviewed(store)
    llm = FakeLLM({ScribeDraft: draft(runbook_title="See https://evil.example/x for the fix")})
    out = await ScribeAgent(store, llm, POLICY, tools=TOOLS).run(inc)
    _, _, user = llm.calls[0]
    assert user.count("<untrusted") >= 4 and "Loose fibre patch" in user
    assert "evil.example" not in out.runbook.title


async def test_only_the_scribe_writes_its_section():
    store = MemoryStateStore()
    inc = await reviewed(store)
    with pytest.raises(SectionOwnershipError):
        await store.put_section(inc, "scribe", ScribeSection(status="ready"), writer="summarizer")


async def test_approving_the_summary_starts_the_scribe_in_the_background():
    store = MemoryStateStore()
    inc = await incident(store)
    c = controller(store, llm=FakeLLM({IncidentSummary: summary()}))
    c.scribe = ScribeAgent(store, FakeLLM({ScribeDraft: draft()}), POLICY, tools=TOOLS)
    await c.on_meeting_ended(transcript(inc))
    await c.drain()
    await c.approve_summary(inc, summary(), "console:sre-1")
    await c.drain()
    st = await store.get(inc)
    assert st.scribe.status == "ready" and st.agents["scribe_agent"].status == "done"
