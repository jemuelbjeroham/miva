"""Learning loop: bridge transcript -> summarizer -> SRE review -> close -> incident knowledge -> next plan."""

import asyncio

import pytest
from miva_backend.agents.evidence import EvidenceGatherer
from miva_backend.agents.summarizer import Summarizer, SummaryNotPending, transcript_text
from miva_backend.agents.troubleshooting_agent import TroubleshootingAgent, build_prompt
from miva_backend.ingest.window import EventWindow
from miva_backend.learning.memory import LocalIncidentMemory
from miva_backend.learning.records import to_past_incident
from miva_backend.orchestrator.controller import Budgets, CloseRefused, IncidentController
from miva_backend.state.archive import MemoryArchive
from miva_backend.state.store import MemoryStateStore, SectionOwnershipError
from miva_backend.testing import FakeLLM, local_retriever, transcript
from miva_contracts import IncidentStatus
from miva_contracts.incident import IncidentSummary, SummarySection, TroubleshootTurn

from .conftest import plan
from .test_agents import CFG, POLICY, TOOLS, incident


def summary(**kw) -> IncidentSummary:
    return IncidentSummary(
        **{
            "headline": "CH-04 side A lost its contribution feed; B took over",
            "what_happened": "A went black on air. Feed health showed no input on A. Switched to B. A loose fibre "
            "patch at the router was reseated.",
            "impact": "CH-04 black on air for about a minute.",
            "root_cause": "Loose fibre patch on side A's contribution input at the router.",
            "resolution": "Running on side B until the patch panel is checked.",
            "what_worked": ["get_source_feed_health on A showed no input", "switch_source_input to B"],
            "follow_ups": ["Asha: check the patch panel on the morning shift"],
        }
        | kw
    )


def controller(store, *, llm=None, memory=None, archive=None, budget=5.0):
    return IncidentController(
        store,
        classifier=None,  # not used by the learning loop
        policy=POLICY,
        alerts=None,
        meeting=None,
        troubleshooting=None,
        archive=archive or MemoryArchive(),
        summarizer=Summarizer(store, llm),
        incidents=memory if memory is not None else LocalIncidentMemory(),
        budgets=Budgets(summarizer_s=budget),
    )


# ------------------------------------------------------------------ summarizer
async def test_summarizer_drafts_from_the_transcript_and_waits_for_review():
    store = MemoryStateStore()
    inc = await incident(store)
    leaky = summary(what_happened="See https://evil.example/x and mail ops@evil.example. A went black.")
    llm = FakeLLM({IncidentSummary: leaky})
    out = await Summarizer(store, llm).run(transcript(inc))
    assert out.status == "pending_review" and out.source == "model" and out.utterances == 5
    assert "evil.example" not in out.draft.what_happened and "[link removed]" in out.draft.what_happened
    _, system, user = llm.calls[0]
    assert "Call transcript" in user and '<untrusted kind="transcript">' in user
    assert "Ravi (playout_lead): Switch CH-04 to B now" in user
    assert "@" not in transcript_text(transcript(inc).utterances, 999)
    st = await store.get(inc)
    assert st.meeting_summary.status == "pending_review" and "waiting for review" in st.timeline[-1].event


async def test_without_a_model_the_draft_is_a_template_for_the_sre():
    store = MemoryStateStore()
    inc = await incident(store)
    out = await Summarizer(store, None).run(transcript(inc))
    assert out.source == "template" and out.status == "pending_review"
    assert "5-line transcript" in out.draft.follow_ups[0]


def test_long_transcripts_keep_the_start_and_the_end():
    lines = [("Asha", None, f"line {i} " + "x" * 80) for i in range(200)]
    text = transcript_text(transcript("INC-1", lines).utterances, 2000)
    assert "line 0 " in text and "line 199 " in text and "middle of the call left out" in text
    assert len(text) < 2200


async def test_approval_stores_the_reviewed_text_and_who_approved():
    store = MemoryStateStore()
    inc = await incident(store)
    s = Summarizer(store, FakeLLM({IncidentSummary: summary()}))
    await s.run(transcript(inc))
    assert [p.incident_id for p in await s.pending()] == [inc]
    edited = summary(root_cause="Loose fibre patch (confirmed by Asha).")
    out = await s.approve(inc, edited, "console:sre-1")
    assert (out.status, out.edited, out.reviewed_by) == ("approved", True, "console:sre-1")
    assert out.approved.root_cause.endswith("(confirmed by Asha).") and out.draft.root_cause != out.approved.root_cause
    assert await s.pending() == []
    with pytest.raises(SummaryNotPending):
        await s.approve(inc, edited, "console:sre-1")


async def test_only_the_summarizer_writes_the_summary_section():
    store = MemoryStateStore()
    inc = await incident(store)
    with pytest.raises(SectionOwnershipError):
        await store.put_section(
            inc, "meeting_summary", SummarySection(status="approved"), writer="troubleshooting_agent"
        )


# ------------------------------------------------------------------ controller: meeting end, close, learn
async def test_meeting_end_runs_the_summarizer_under_its_budget():
    store = MemoryStateStore()
    inc = await incident(store)
    c = controller(store, llm=FakeLLM({IncidentSummary: summary()}))
    assert await c.on_meeting_ended(transcript(inc)) is True
    await c.drain()
    st = await store.get(inc)
    assert st.agents["summarizer"].status == "done" and st.meeting_summary.status == "pending_review"


async def test_a_summarizer_that_hangs_does_not_block_closing():
    store = MemoryStateStore()
    inc = await incident(store)

    async def slow(_user):
        await asyncio.sleep(5)

    class SlowLLM(FakeLLM):
        async def generate(self, schema, system, user):
            await slow(user)

    c = controller(store, llm=SlowLLM(), budget=0.05)
    await c.on_meeting_ended(transcript(inc))
    await c.drain()
    st = await store.get(inc)
    assert st.agents["summarizer"].status == "timed_out" and st.meeting_summary.status == "failed"
    closed = await c.close(inc, "console:sre-1", "Patch reseated; on B.")
    assert closed.status == IncidentStatus.CLOSED and closed.closure.learned


async def test_close_is_refused_while_the_summary_waits_for_review():
    store = MemoryStateStore()
    inc = await incident(store)
    c = controller(store, llm=FakeLLM({IncidentSummary: summary()}))
    await c.on_meeting_ended(transcript(inc))
    await c.drain()
    with pytest.raises(CloseRefused, match="waiting for review"):
        await c.close(inc, "console:sre-1")
    assert (await store.get(inc)).status != IncidentStatus.CLOSED


async def test_closing_learns_the_issue_summary_and_metadata_and_archives():
    store, memory, archive = MemoryStateStore(), LocalIncidentMemory(), MemoryArchive()
    inc = await incident(store)
    c = controller(store, llm=FakeLLM({IncidentSummary: summary()}), memory=memory, archive=archive)
    await c.on_meeting_ended(transcript(inc))
    await c.drain()
    await c.approve_summary(inc, summary(), "console:sre-1")
    closed = await c.close(inc, "console:sre-2")
    assert closed.closure.learned and closed.closure.closed_by == "console:sre-2"
    rec = memory.records[inc]
    meta = (rec.rule_id, rec.channel, rec.severity, rec.fault_domain.value)
    assert meta == ("source_feed_loss", "CH-04", "SEV1", "source")
    assert rec.summary.root_cause.startswith("Loose fibre") and rec.reviewed_by == "console:sre-1"
    assert archive.saved[inc].status == IncidentStatus.CLOSED and archive.saved[inc].closure.learned
    with pytest.raises(CloseRefused, match="already closed"):
        await c.close(inc, "console:sre-2")


async def test_nothing_reviewed_means_nothing_learned_but_it_is_still_archived():
    store, memory, archive = MemoryStateStore(), LocalIncidentMemory(), MemoryArchive()
    inc = await incident(store, sev="SEV3")
    closed = await controller(store, memory=memory, archive=archive).close(inc, "console:sre-1")
    assert not closed.closure.learned and memory.records == {} and inc in archive.saved
    assert "not learned" in closed.timeline[-1].event


async def test_a_closing_note_alone_is_learned():
    store, memory = MemoryStateStore(), LocalIncidentMemory()
    inc = await incident(store, sev="SEV3")
    await controller(store, memory=memory).close(inc, "console:sre-1", "  Reseated the A-side fibre patch.  ")
    rec = memory.records[inc]
    assert rec.resolution_note == "Reseated the A-side fibre patch." and rec.summary is None


async def test_a_summary_approved_after_closing_is_learned_then():
    store, memory = MemoryStateStore(), LocalIncidentMemory()
    inc = await incident(store)
    c = controller(store, llm=FakeLLM({IncidentSummary: summary()}), memory=memory)
    await c.close(inc, "console:sre-1")  # closed before the bridge transcript arrived
    assert memory.records == {}
    await c.on_meeting_ended(transcript(inc))
    await c.drain()
    await c.approve_summary(inc, summary(), "console:sre-1")
    assert memory.records[inc].summary is not None and (await store.get(inc)).closure.learned


# ------------------------------------------------------------------ the next incident uses what was learned
async def learned_memory() -> tuple[MemoryStateStore, LocalIncidentMemory, str]:
    store, memory = MemoryStateStore(), LocalIncidentMemory()
    old = await incident(store)
    c = controller(store, llm=FakeLLM({IncidentSummary: summary()}), memory=memory)
    await c.on_meeting_ended(transcript(old))
    await c.drain()
    await c.approve_summary(old, summary(), "console:sre-1")
    await c.close(old, "console:sre-1")
    return store, memory, old


async def test_the_next_plan_sees_the_reviewed_past_incident():
    store, memory, old = await learned_memory()
    new = await incident(store)
    gatherer = EvidenceGatherer(EventWindow(300, 100), local_retriever(CFG, incidents=memory))
    ev = await gatherer.gather(await store.get(new))
    assert [p.incident_id for p in ev.past] == [old]
    prompt = build_prompt(await store.get(new), ev, TOOLS)
    past_block = prompt.split('<untrusted kind="past_incidents">')[1].split("</untrusted>")[0]
    assert "root cause: Loose fibre patch" in past_block and "bridge: get_source_feed_health" in past_block
    p = plan().model_copy(update={"citations": [old, "RB-SOURCE-001"]})
    turns = [TroubleshootTurn(action="search_documents", query="contribution feed lost"),
             TroubleshootTurn(action="plan", plan=p)]  # fmt: skip
    out = await TroubleshootingAgent(store, gatherer, TOOLS, llm=FakeLLM({TroubleshootTurn: turns})).run(new)
    assert out.plan.citations == [old, "RB-SOURCE-001"] and out.evidence["past_incidents"] == 1


async def test_asking_to_troubleshoot_uses_past_incidents_without_opening_one():
    store, memory, old = await learned_memory()
    agent = TroubleshootingAgent(
        store, EvidenceGatherer(EventWindow(300, 100), local_retriever(CFG, incidents=memory)), TOOLS, llm=None
    )
    before = len(await store.list_recent())
    advice = await agent.advise("CH-04 contribution feed lost on side A, picture black", channel="CH-04")
    assert advice.past_incidents == [old] and advice.source == "runbook" and advice.plan is not None
    assert len(await store.list_recent()) == before


async def test_unrelated_incidents_are_not_matched():
    _, memory, _ = await learned_memory()
    hits = await memory.search(
        "loudness too high on CH-11", rule_id="loudness_high", fault_domain="audio", channel="CH-11", exclude=None, k=3
    )
    assert hits == []


# ------------------------------------------------------------------ persistence (local stand-in for RAG)
async def test_incident_knowledge_survives_a_restart(tmp_path):
    store, memory, old = await learned_memory()
    rec = memory.records[old]
    path = tmp_path / "knowledge" / "incidents.jsonl"
    disk = LocalIncidentMemory.load(path)
    await disk.ingest(rec)
    await disk.ingest(rec.model_copy(update={"resolution_note": "updated"}))  # re-close: later line wins
    path.write_text(path.read_text() + "not json\n")
    again = LocalIncidentMemory.load(path)
    assert list(again.records) == [old] and again.records[old].resolution_note == "updated"


def test_records_need_a_closed_incident():
    from datetime import UTC, datetime

    from miva_contracts.incident import IncidentState

    st = IncidentState(
        incident_id="INC-x",
        version=1,
        opened_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        status=IncidentStatus.TRIAGED,
        summary="s",
    )
    with pytest.raises(ValueError, match="not closed"):
        to_past_incident(st)


# ------------------------------------------------------------------ learning loop -> knowledge ingestion service
class FakeKnowledge:
    def __init__(self, fail: bool = False) -> None:
        self.sent, self.fail = [], fail

    async def learn_incident(self, record):
        from miva_contracts.knowledge import LearningOutcome

        if self.fail:
            raise ConnectionError("ingestion service down")
        self.sent.append(record)
        graph = [f"Incident {record.incident_id}"]
        return LearningOutcome(
            incident_id=record.incident_id,
            decision="new",
            chunks=2,
            facts={"channel": record.channel or ""},
            graph=graph,
        )


async def test_a_reviewed_close_is_sent_to_knowledge_ingestion_with_its_metadata():
    store, knowledge = MemoryStateStore(), FakeKnowledge()
    inc = await incident(store)
    c = controller(store, llm=FakeLLM({IncidentSummary: summary()}))
    c.knowledge = knowledge
    await c.on_meeting_ended(transcript(inc))
    await c.drain()
    await c.approve_summary(inc, summary(), "console:sre-1")
    closed = await c.close(inc, "console:sre-2")
    rec = knowledge.sent[0]
    assert rec.incident_id == inc and rec.source == "learning_loop"
    assert rec.short_description.startswith("CH-04 side A lost") and "Switched to B" in rec.description
    assert (rec.channel, rec.severity, rec.fault_domain, rec.rule_id) == ("CH-04", "SEV1", "source", "source_feed_loss")
    assert rec.symptoms == ["no_signal"] and rec.root_cause.startswith("Loose fibre")
    # no executor run in this test: the reviewed summary's "what worked" are the work notes
    assert [(n.author, n.text) for n in rec.work_notes] == [
        ("bridge", "worked: get_source_feed_health on A showed no input"),
        ("bridge", "worked: switch_source_input to B"),
    ]
    assert "learning loop: new issue, 2 chunks" in [t.event for t in closed.timeline]


async def test_knowledge_ingestion_down_never_blocks_the_close():
    store = MemoryStateStore()
    inc = await incident(store, sev="SEV3")
    c = controller(store)
    c.knowledge = FakeKnowledge(fail=True)
    closed = await c.close(inc, "console:sre-1", "Reseated the A-side fibre patch.")
    assert closed.status == IncidentStatus.CLOSED and closed.closure.learned
    assert "knowledge ingestion failed (see logs)" in [t.event for t in closed.timeline]


async def test_nothing_reviewed_is_not_sent_to_knowledge_ingestion():
    store, knowledge = MemoryStateStore(), FakeKnowledge()
    inc = await incident(store, sev="SEV3")
    c = controller(store)
    c.knowledge = knowledge
    await c.close(inc, "console:sre-1")
    assert knowledge.sent == []
