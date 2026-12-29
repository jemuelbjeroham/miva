"""The learning-loop demo path, piece by piece (no model anywhere):

trace the signal path -> a person asks MIVA to restart the encoder (approved) -> on the incident -> closed -> the
learned record names what was fixed -> the same issue on another channel -> the plan is last time's fix, here."""

from miva_backend.actions.log import ActionLog
from miva_backend.agents.executor_agent import fill_args
from miva_backend.agents.troubleshooting_agent import (
    POD_TOOLS,
    known_issue,
    plan_from_known_issue,
    plan_from_request,
    plan_from_runbook,
    step_systems,
    unbacked_actions,
    wrong_system,
)
from miva_backend.closing.desk import build_draft, fix_lines
from miva_backend.learning.records import fixes, issue_systems, to_incident_record
from miva_backend.orchestrator.controller import trace_line
from miva_backend.state.store import MemoryStateStore
from miva_contracts import FaultDomain, IncidentStatus, Side
from miva_contracts.console import ActionRecord
from miva_contracts.incident import ClosureSection, Hypothesis, Situation, TroubleshootingPlan, TroubleshootStep
from miva_contracts.retrieval import DocumentSearchResult, RetrievedDocument, RetrievedIncident, SearchStats

from .test_agents import incident

SYSTEMS = "^(source|playout|frame_sync|audio|encoder|probe|link)$"
RESTART = {"properties": {"channel": {"type": "string"}, "system": {"type": "string", "pattern": SYSTEMS}},
           "required": ["channel", "system"]}  # fmt: skip
CHECK = {"properties": {"channel": {"type": "string"}, "system": {"anyOf": [{"pattern": SYSTEMS}, {"type": "null"}]}}}


def encoder_situation(channel: str = "CH-04") -> Situation:
    c = channel.lower().replace("-", "")
    return Situation(
        status="localised", channel=channel, side=Side.A, suspected_component=f"encoder-{c}-a",
        component_type="encoder", fault_domain=FaultDomain.PLAYOUT, confidence=0.85, confident=True,
        symptoms=["macroblocking"], reasons=["rule component_reports_fault: component_fault=True, input_ok=True"],
    )  # fmt: skip


def test_the_trace_walks_the_path_and_marks_where_it_broke():
    chain = ["source-ch04-a", "playout-ch04-a", "frame_sync-ch04-a", "audio-ch04-a", "encoder-ch04-a"]
    line = trace_line(encoder_situation(), chain, lambda c: c.split("-")[0], "probe-ch04-a")
    assert line == (
        "traced CH-04 side A: source ✓ → playout ✓ → frame sync ✓ → audio ✓ → encoder ✗ → probe (macroblocking): "
        "fault at encoder-ch04-a (confidence 0.85, confident)"
    )


async def test_an_action_asked_on_the_console_lands_on_the_channels_open_incident_and_is_learned():
    store = MemoryStateStore()
    iid = await incident(store, rule="component_reports_fault", domain=FaultDomain.PLAYOUT)
    await store.put_section(iid, "situation", encoder_situation(), writer="correlator")
    log = ActionLog(store)
    rec = ActionRecord(incident_hint="console:sre-1", tool="restart_pod", agent="sre", approved_by="Asha",
                       args={"channel": "CH-04", "system": "encoder"}, result="cleared encoder_degraded")  # fmt: skip
    out = await log.record(rec)
    none = await log.record(rec.model_copy(update={"args": {"channel": "CH-99", "system": "encoder"}}))
    st = await store.get(iid)
    assert out.incident_id == iid and out.recorded and none.recorded is False
    assert fix_lines(st) == ["restart_pod encoder CH-04 (asked on the SRE console, approved by Asha)"]
    draft = build_draft(st, st.opened_at)
    assert "restart_pod encoder CH-04" in draft.resolution
    await store.put_section(iid, "closure", ClosureSection(closed_by="console:sre-1", resolution_note="restarted"),
                            writer="controller")  # fmt: skip
    await store.set_status(iid, IncidentStatus.CLOSED)
    r = to_incident_record(await store.get(iid))
    assert fixes(st) == [("restart_pod", "encoder")] and issue_systems(st) == ["encoder"]
    assert r.systems == ["encoder"] and r.symptoms == ["macroblocking"] and r.tags == ["fix:restart_pod:encoder"]
    assert "fix: restart_pod encoder" in r.resolution
    assert any("asked of MIVA: restart_pod encoder" in n.text for n in r.work_notes)


async def test_the_same_issue_on_another_channel_gets_last_times_fix_on_this_channel():
    store = MemoryStateStore()
    iid = await incident(store, rule="component_reports_fault", domain=FaultDomain.PLAYOUT)
    await store.put_section(iid, "situation", encoder_situation("CH-04"), writer="correlator")
    st = await store.get(iid)
    learned = RetrievedIncident(
        incident_id="INC-0001aaaa", score=0.8, short_description="CH-01 A picture breaking up into blocks",
        channel="CH-01", rule_id="component_reports_fault", systems=["encoder"], symptoms=["macroblocking"],
        resolution="fix: restart_pod encoder", tags=["fix:restart_pod:encoder"],
    )  # fmt: skip
    other = learned.model_copy(update={"incident_id": "INC-0002bbbb", "systems": ["playout"],
                                       "tags": ["fix:restart_pod:playout"]})  # fmt: skip
    no_fix = learned.model_copy(update={"incident_id": "INC-0003cccc", "tags": []})
    assert known_issue(st, [other, no_fix]) is None, "another system, or no recorded fix: not a known fix"
    p, fx = known_issue(st, [other, learned])
    plan = plan_from_known_issue(st, p, fx)
    assert plan.citations == ["INC-0001aaaa"] and plan.confidence == "high"
    assert plan.summary.startswith("Known issue: same as INC-0001aaaa on CH-01")
    [check, restart, confirm] = plan.steps
    assert (check.tool, restart.tool, confirm.tool) == ("check_pod_status", "restart_pod", None)
    # the executor fills channel from THIS incident and the system from the step's words: no model choice
    assert fill_args(restart, RESTART, st) == ({"channel": "CH-04", "system": "encoder"}, [])
    assert fill_args(check, CHECK, st)[0] == {"channel": "CH-04", "system": "encoder"}
    unsure = st.model_copy(update={"situation": encoder_situation().model_copy(update={"confident": False})})
    assert known_issue(unsure, [learned]) is None, "T1 not confident: the model and the gate decide"


PLAYOUT_RUNBOOK = """1. Check the playout pods on the channel: which side is down (check_pod_status).
2. Read the playout and router logs (query_logs).
3. Restart the crashed playout pod on the lost side (restart_pod, medium risk, needs approval).
4. Confirm the probes are clean on both sides."""


def test_a_runbook_for_another_system_never_plans_an_encoder_fault():
    """GKE rehearsal 2026-12-29: an encoder crash got the playout-crash runbook, and MIVA restarted the playout."""
    plan = plan_from_runbook("RB-PLAYOUT-002", "Playout pod crashed", PLAYOUT_RUNBOOK, {"check_pod_status",
                             "restart_pod"}, summary="s", confidence="high", cause="c", evidence=[])  # fmt: skip
    assert wrong_system(plan, "encoder", POD_TOOLS) == ["check_pod_status playout", "restart_pod playout"]
    assert wrong_system(plan, "playout", POD_TOOLS) == [], "a playout fault still gets its runbook"
    assert step_systems("Restart the frame sync on CH-04") == {"frame_sync"}


def test_a_new_issue_gets_no_restart_until_miva_has_learned_it():
    """Run 1 of the demo: nothing MIVA learned or was given backs restarting the encoder, so no plan step does it
    (findings only, a person asks); run 2: the learned incident backs it."""
    restart = TroubleshootStep(n=2, action="Restart the encoder pod on CH-04 (restart_pod)", tool="restart_pod",
                               why="vendor notes say a restart clears it")  # fmt: skip
    model_plan = TroubleshootingPlan(summary="s", hypotheses=[Hypothesis(cause="encoder hung", likelihood="high")],
                                     steps=[restart], citations=["DOC-ENCODER-NOTES"],
                                     confidence="high")  # fmt: skip
    notes = DocumentSearchResult(
        query="encoder", hits=[RetrievedDocument(document_id="DOC-ENCODER-NOTES", title="Encoder field notes",
                                                 doc_type="vendor_manual", score=0.9)],
        sufficient=True, stats=SearchStats(candidates=1, reranker="lexical", min_score=0.3, best_score=0.9),
    )  # fmt: skip
    assert unbacked_actions(model_plan, [notes], []) == ["restart_pod encoder"]
    learned = RetrievedIncident(incident_id="INC-0001aaaa", score=0.8, short_description="CH-01 encoder crash",
                                tags=["fix:restart_pod:encoder"])  # fmt: skip
    cites = model_plan.model_copy(update={"citations": ["INC-0001aaaa"]})
    assert unbacked_actions(cites, [], [learned]) == [], "the learned fix backs it"
    other = learned.model_copy(update={"tags": ["fix:restart_pod:playout"]})
    assert unbacked_actions(cites, [], [other]) == ["restart_pod encoder"], "a fix for another system does not"


async def test_a_restart_a_person_asks_for_is_the_next_plan_on_this_channel():
    store = MemoryStateStore()
    iid = await incident(store, rule="component_reports_fault", domain=FaultDomain.PLAYOUT)
    await store.put_section(iid, "situation", encoder_situation(), writer="correlator")
    st = await store.get(iid)
    plan = plan_from_request(st, "encoder", "miva:meeting")
    [check, restart, confirm] = plan.steps
    assert (check.tool, restart.tool, confirm.tool) == ("check_pod_status", "restart_pod", None)
    assert fill_args(restart, RESTART, st) == ({"channel": "CH-04", "system": "encoder"}, [])
    assert plan.citations == [] and "no learned fix" in plan.summary
