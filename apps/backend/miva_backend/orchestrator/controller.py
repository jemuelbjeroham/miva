"""Incident controller: the one place that decides what happens to an incident (deterministic code).

on_signal(signal):
    T1 first (correlator, no model): where the fault is, how sure, what it hits -> the `situation` section
    an incident is open for (rule, channel)          -> merge the repeat signal into it
    an incident opened recently on the same channel  -> merge it as a related signal (one fault, one incident);
                                                        if its rule floor is worse, re-triage and start only the
                                                        agents that have not run yet (e.g. alert + bridge)
    otherwise                                        -> open it in the state store and run the graph:
        classify (Jev severity) -> route (fault domain -> owning team; router agent, only when neither the rule
        nor a confident T1 named it) -> policy says what to start -> alert | meeting_manager | troubleshooting_agent
        in parallel, each under its own time budget -> finalize (archive)
        troubleshooting_agent = the remediation graph: plan -> executor runs it (if severity.yaml `execute`)
            -> handed back (a step failed / not as expected) -> re-plan -> executor ... (at most max_replans)
Every agent run is recorded in the state (`agents.<name>`: running / done / failed / timed_out) and in MIVA's
activity feed (the SRE console's live view). A failing agent never stops the others.

start_execution(id, by): a handoff asked the executor to run the incident's plan (or to plan first if none is
posted). One remediation at a time per incident; every action still waits for a person's approval.

Learning loop (also decided here):
    on_meeting_ended(transcript)  -> summarizer drafts the summary (pending_review) under its time budget
    approve_summary(id, text, by) -> the SRE's reviewed text is stored; on a closed incident it is learned now;
                                     the scribe drafts a runbook / alert rule / routing change from it (drafts)
    close(id, by, note)           -> refused while a summary waits for review; then status closed, the issue +
                                     approved summary + metadata go to incident knowledge (only if a person
                                     reviewed something: approved summary or closing note), and the incident
                                     is archived (database)
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from miva_contracts import IncidentStatus, Signal
from miva_contracts.incident import (
    AgentRun,
    ClosureSection,
    DetectionSection,
    IncidentState,
    IncidentSummary,
    MeetingTranscript,
    RoutingVerdict,
    Situation,
    SummarySection,
)
from miva_observability import bind_context, get_logger

from ..activity.feed import Activity, NullActivity
from ..agents.caller_agent import CallerAgent
from ..agents.executor_agent import ExecutorAgent
from ..agents.meeting_manager import MeetingManager
from ..agents.router_agent import RouterAgent
from ..agents.scribe_agent import ScribeAgent
from ..agents.summarizer import Summarizer
from ..agents.troubleshooting_agent import TroubleshootingAgent
from ..classifiers.severity import SeverityClassifier, worse
from ..clients.knowledge import KnowledgeIngestion
from ..correlator.engine import Correlator

if TYPE_CHECKING:
    from ..tickets.gateway import TicketGateway
    from ..triage.desk import TriageDesk
from ..graph import (
    AgentNodes,
    IncidentGraphState,
    RemediationNodes,
    RemediationState,
    build_graph,
    build_remediation_graph,
)
from ..learning.memory import IncidentMemory
from ..learning.records import to_incident_record, to_past_incident
from ..notify.alerts import AlertNotifier
from ..state.archive import IncidentArchive
from ..state.store import StateStore, UnknownIncident
from .policy import Policy

log = get_logger(__name__)


# graph branch -> the agent name it records in the state
AGENT_OF = {
    "alert": "alert_notifier",
    "meeting_manager": "meeting_manager",
    "troubleshooting_agent": "troubleshooting_agent",
    "caller_agent": "caller_agent",
}

# MIVA's activity feed names each agent by its code name; what MIVA's own code decides (open, triage, merge,
# approvals, close) is "miva_system".
SYSTEM = "miva_system"
DISPLAY: dict[str, str] = {}  # agent -> feed name, when it differs from the code name
LEARNING = "learning_loop"  # the feed's name for the learning loop's steps after a close

STARTING = {  # what the agent is doing when it starts (the feed's "running" line)
    "alert_notifier": "alerting the SRE console",
    "caller_agent": "calling the on-call ladder",
    "meeting_manager": "opening the bridge",
    "troubleshooting_agent": "looking for a plan: runbooks and past incidents",
    "router_agent": "finding the team that owns the fault",
    "summarizer": "drafting the incident summary",
    "scribe_agent": "drafting the knowledge change",
}


def trace_line(sit: Situation, chain: list[str], type_of: Callable[[str], str | None], probe: str | None) -> str:
    """T1's walk along the signal path, for the feed (code-built from the topology and the situation):
    "traced CH-01 side A: source ✓ → playout ✓ → frame sync ✓ → audio ✓ → encoder ✗ → probe (macroblocking):
    fault at encoder-ch01-a". Upstream of the suspect is healthy (T1 localises to the first faulty component)."""
    name = lambda c: (type_of(c) or c).replace("_", " ")  # noqa: E731
    where = f"{sit.channel} side {sit.side.value}" if sit.side else (sit.channel or "?")
    suspect = sit.suspected_component
    marks, seen = [], False
    for c in chain:
        if c == suspect:
            marks.append(f"{name(c)} ✗")
            seen = True
        else:
            marks.append(name(c) if seen or suspect is None else f"{name(c)} ✓")
    if probe:
        sym = f" ({', '.join(s.replace('_', ' ') for s in sit.symptoms)})" if sit.symptoms else ""
        marks.append(("probe ✗" if probe == suspect else "probe") + sym)
    path = " → ".join(marks) or "no path in the topology"
    if sit.status == "localised" and suspect:
        verdict = f"fault at {suspect} (confidence {sit.confidence:.2f}{', confident' if sit.confident else ''})"
    else:
        verdict = f"{sit.status}: no single component to blame"
    return f"traced {where}: {path}: {verdict}"


def both_sides(before: Situation | None, now: Situation) -> Situation:
    """An alarm from the other side of the channel joined the incident (the duplicate check's redundant pair): the
    incident now covers both paths. T1's first localisation stays (where the outage started); the paths and
    evidence add up, so later alarms from either side are in scope."""
    if before is None or before.side is None or now.side is None or before.side == now.side:
        return now
    if before.channel != now.channel:
        return now
    paths = list(dict.fromkeys([*before.affected_paths, *now.affected_paths]))
    note = f"side {now.side.value} also down ({now.suspected_component or 'unknown'}): both paths affected"
    return before.model_copy(
        update={
            "affected_paths": paths,
            "reasons": [*before.reasons, note][-12:],
            "evidence_refs": list(dict.fromkeys([*before.evidence_refs, *now.evidence_refs]))[:20],
            "alarm_ids": list(dict.fromkeys([*before.alarm_ids, *now.alarm_ids])),
        }
    )


@dataclass(frozen=True)
class SignalOutcome:
    incident_id: str | None  # None: the duplicate check asked the SRE (ambiguous) and nothing is decided yet
    merged: bool
    notice_id: str | None = None  # the triage notice shown on the SRE console, when there is one


@dataclass(frozen=True)
class Budgets:
    alert_s: float = 5.0
    meeting_s: float = 60.0
    troubleshooting_s: float = 90.0
    summarizer_s: float = 90.0
    executor_s: float = 1200.0  # a whole plan run, approvals included
    caller_s: float = 30.0  # hand the call to the caller agent (it rings and escalates on its own)
    scribe_s: float = 120.0  # drafts after the summary is approved (Gemini, then the rule editor)
    router_s: float = 20.0  # Jev, then the Gemini fallback; over budget: routing.yaml's fallback team


class CloseRefused(RuntimeError):
    """The incident can't be closed yet (already closed, or its summary is still being drafted / reviewed)."""


class IncidentController:
    def __init__(
        self,
        store: StateStore,
        classifier: SeverityClassifier,
        policy: Policy,
        *,
        alerts: AlertNotifier,
        meeting: MeetingManager | None,
        troubleshooting: TroubleshootingAgent | None,
        archive: IncidentArchive,
        summarizer: Summarizer | None = None,
        incidents: IncidentMemory | None = None,
        knowledge: KnowledgeIngestion | None = None,
        budgets: Budgets = Budgets(),
        executor: ExecutorAgent | None = None,
        activity: Activity | None = None,
        execute_plans: bool = True,
        max_replans: int = 1,
        correlator: Correlator | None = None,
        caller: CallerAgent | None = None,
        router: RouterAgent | None = None,
        scribe: ScribeAgent | None = None,
    ) -> None:
        self.store, self.classifier, self.policy = store, classifier, policy
        self.alerts, self.meeting, self.troubleshooting = alerts, meeting, troubleshooting
        self.archive, self.budgets = archive, budgets
        self.summarizer, self.incidents, self.knowledge = summarizer, incidents, knowledge
        self.executor, self.activity = executor, activity or NullActivity()
        self.execute_plans, self.max_replans = execute_plans, max_replans
        self.correlator = correlator
        self.caller = caller
        self.router = router
        self.scribe = scribe
        self.triage: TriageDesk | None = None  # set by the composition root (it needs the ticket desk)
        self.tickets: TicketGateway | None = None  # set by the composition root: a closed incident closes its ticket
        self.graph = build_graph(self._nodes())
        self.remediation = build_remediation_graph(
            RemediationNodes(plan=self._r_plan, execute=self._r_execute, replan=self._r_replan)
        )
        self._tasks: set[asyncio.Task] = set()
        self._remediating: set[str] = set()  # incidents with a remediation running (one at a time)
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ entry
    async def on_signal(self, signal: Signal) -> SignalOutcome:
        """A person's report (operator / SRE console), or a detection when the duplicate check is off: join the
        incident open for the rule or the channel, else open one."""
        async with self._lock:  # one decision at a time: two repeats must not open two incidents
            existing = await self.store.find_open(signal.detector, signal.channel)
            if existing is None and signal.channel:
                existing = await self.store.find_open_on_channel(signal.channel)
            if existing:
                await self.attach(existing, signal)
                return SignalOutcome(existing, merged=True)
            iid = await self.open_new(signal)
        return SignalOutcome(iid, merged=False)

    async def on_detection(self, signal: Signal) -> SignalOutcome:
        """An alarm MIVA's detector raised: the duplicate check decides new / duplicate / ask (triage/desk.py)."""
        if self.triage is None:
            return await self.on_signal(signal)
        return await self.triage.handle(signal)

    @property
    def lock(self) -> asyncio.Lock:
        return self._lock

    async def attach(self, incident_id: str, signal: Signal) -> None:
        """Fold a signal into an open incident as evidence (the caller holds the lock). A worse floor re-triages
        it (severity only goes up; never a second bridge or plan)."""
        before = await self.store.get(incident_id)
        det = before.detection if before else None
        new_kind = det is None or signal.detector != det.rule_id or signal.side != det.signal.side
        retriage = await self._merge(incident_id, signal)
        await self._situate(incident_id, signal)
        if new_kind:  # a repeat of the incident's own alarm is evidence, not news
            side = f" side {signal.side.value}" if signal.side else ""
            await self.activity.note(
                incident_id, SYSTEM, f"attached a {signal.detector} alarm on {signal.channel or 'the estate'}{side}",
                detail="severity re-checked" if retriage else None,
            )  # fmt: skip
        log.info(
            "signal merged into open incident",
            extra={"incident_id": incident_id, "detector": signal.detector, "retriage": retriage},
        )
        if retriage:
            self._start(incident_id, signal)

    async def open_new(self, signal: Signal, *, hold_bridge: bool = False) -> str:
        """Open an incident and start its flow (the caller holds the lock). `hold_bridge`: a provisional incident
        (an unanswered duplicate question): no bridge until a person confirms it is a new issue."""
        team = self.policy.team_for(signal.fault_domain)
        st = await self.store.open_incident(
            signal,
            DetectionSection(
                signal=signal,
                rule_id=signal.detector,
                fault_domain=signal.fault_domain,
                owning_team=team,
                evidence_count=1,
            ),
        )
        log.info(
            "incident opened",
            extra={"incident_id": st.incident_id, "detector": signal.detector, "channel": signal.channel, "team": team,
                   "hold_bridge": hold_bridge},
        )  # fmt: skip
        await self._situate(st.incident_id, signal)
        await self.activity.note(
            st.incident_id, SYSTEM, f"opened the incident on {signal.channel or 'the estate'} ({signal.detector})"
        )
        if hold_bridge:
            await self.store.add_timeline(
                st.incident_id, "controller", "provisional: no bridge until a person confirms"
            )
        self._start(st.incident_id, signal, hold_bridge=hold_bridge)
        return st.incident_id

    async def merge_into(self, incident_id: str, target_id: str, by: str) -> None:
        """A provisional incident turned out to be the same issue as `target_id`: close it as a duplicate (no
        learning: nothing was reviewed) and note it on both."""
        async with self._lock:
            st = await self.store.get(incident_id)
            if st is None or st.status == IncidentStatus.CLOSED:
                return
            note = f"duplicate of {target_id} ({by})"
            await self.store.put_section(
                incident_id, "closure", ClosureSection(closed_by=by, resolution_note=note), writer="controller"
            )
            await self.store.set_status(incident_id, IncidentStatus.CLOSED)
            await self.store.add_timeline(incident_id, "controller", f"closed: {note}")
            await self.store.add_timeline(target_id, "controller", f"{incident_id} merged into this incident ({by})")
        if self.correlator is not None:
            await self.correlator.clear(incident_id)
        final = await self.store.get(incident_id)
        if final is not None:
            try:
                await self.archive.save(final)
            except Exception:  # noqa: BLE001
                log.warning("archive save failed", exc_info=True)
        log.info("incident merged as a duplicate", extra={"incident_id": incident_id, "into": target_id, "by": by})

    async def retry_remediation(self, incident_id: str, reason: str) -> bool:
        """The watcher saw something change (findings -> T1 confident, a relapse): plan again, and run the plan if
        severity policy says so. MIVA's act-or-findings gate still decides. False if one is already running."""
        if self.troubleshooting is None or incident_id in self._remediating:
            return False
        st = await self.store.get(incident_id)
        if st is None or st.status == IncidentStatus.CLOSED:
            return False
        execute = bool(
            self.executor is not None and self.execute_plans and st.severity
            and self.policy.actions(st.severity.label).execute
        )  # fmt: skip
        await self.store.add_timeline(incident_id, "controller", f"planning again: {reason}"[:300])
        self._remediating.add(incident_id)

        async def work() -> None:
            try:
                with bind_context(incident_id=incident_id):
                    await self.remediation.ainvoke(
                        RemediationState(
                            incident_id=incident_id,
                            execute=execute,
                            max_replans=self.max_replans,
                            requested_by="watcher",
                        )  # fmt: skip
                    )
            except Exception:  # noqa: BLE001
                log.warning("re-plan failed", exc_info=True)
            finally:
                self._remediating.discard(incident_id)

        task = asyncio.create_task(work(), name=f"replan-{incident_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        log.info("remediation retried", extra={"incident_id": incident_id, "reason": reason[:200]})
        return True

    def reassess(self, incident_id: str, signal: Signal) -> None:
        """New information joined an open incident (e.g. an operator report): classify again with it. Severity never
        drops, and only agents that have not run yet start (never a second bridge or plan)."""
        log.info("incident re-assessed", extra={"incident_id": incident_id, "detector": signal.detector})
        self._start(incident_id, signal)

    def start_bridge(self, incident_id: str, *, requested_by: str) -> asyncio.Task | None:
        """Someone asked for a bridge (console): run the meeting manager now, in the background, recorded like
        any agent run. Returns its task (the caller may wait on it), or None when there is no meeting manager."""
        if self.meeting is None:
            return None
        meeting = self.meeting
        budget = self.budgets.meeting_s

        async def work() -> None:
            with bind_context(incident_id=incident_id):
                await self._guard(incident_id, "meeting_manager", budget, lambda: meeting.run(incident_id, share=False))

        task = asyncio.create_task(work(), name=f"bridge-{incident_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        log.info("bridge started on request", extra={"incident_id": incident_id, "requested_by": requested_by})
        return task

    def start_call(self, incident_id: str, *, requested_by: str) -> asyncio.Task | None:
        """Phone the on-call ladder now (a provisional incident was confirmed), in the background, recorded like any
        agent run. None when there is no caller agent."""
        if self.caller is None:
            return None
        caller = self.caller
        budget = self.budgets.caller_s

        async def work() -> None:
            with bind_context(incident_id=incident_id):
                await self._guard(incident_id, "caller_agent", budget, lambda: caller.run(incident_id))

        task = asyncio.create_task(work(), name=f"call-{incident_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        log.info("on-call call started on request", extra={"incident_id": incident_id, "requested_by": requested_by})
        return task

    async def resume_plan(self, incident_id: str, *, requested_by: str, max_resumes: int) -> tuple[str, str]:
        """A person asked MIVA to ask again for the action whose approval expired (or was rejected): the executor
        continues the same plan from that step with a NEW approval (MCP resume_plan). Code decides whether it may:
        (outcome, detail), outcome = started | running | closed | nothing_stopped | limit | unavailable | unknown."""
        if self.executor is None:
            return "unavailable", "the executor is not running"
        st = await self.store.get(incident_id)
        if st is None:
            return "unknown", f"no incident {incident_id}"
        if st.status == IncidentStatus.CLOSED:
            return "closed", f"{incident_id} is closed"
        if incident_id in self._remediating:
            return "running", "MIVA is already working the plan: approve or reject the waiting step on the SRE console"
        ex, ts = st.execution, st.troubleshooting
        stopped = next((r for r in ex.steps if r.status in ("expired", "rejected")), None) if ex else None
        if ex is None or ex.status != "stopped" or stopped is None or ts is None or ts.revision != ex.plan_revision:
            return "nothing_stopped", "no step is waiting to be asked again (the plan did not stop at an approval)"
        if ex.resumes >= max_resumes:
            return "limit", f"asked again {ex.resumes} times already: run the step by hand, or re-plan"
        state = RemediationState(
            incident_id=incident_id, start="execute", execute=True, resume=True,
            max_replans=self.max_replans, requested_by=requested_by,
        )  # fmt: skip
        self._remediating.add(incident_id)

        async def work() -> None:
            with bind_context(incident_id=incident_id):
                try:
                    await self.remediation.ainvoke(state)
                except Exception:
                    log.exception("resumed remediation failed")
                finally:
                    self._remediating.discard(incident_id)

        task = asyncio.create_task(work(), name=f"resume-{incident_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        log.info("plan resumed on request", extra={"incident_id": incident_id, "step": stopped.n, "by": requested_by})
        return "started", f"asking again for step {stopped.n} ({stopped.tool}): approve it on the SRE console"

    async def request_restart(self, incident_id: str, system: str, *, requested_by: str) -> tuple[str, str]:
        """A person asked MIVA to restart a system (MCP request_restart, on the bridge): it becomes the incident's next
        plan revision and the executor runs it; the restart waits for Approve on the SRE console, and once it ran the
        learning loop learns it as the fix. (outcome, detail): started | running | closed | unavailable | unknown."""
        if self.executor is None or self.troubleshooting is None:
            return "unavailable", "the executor is not running"
        st = await self.store.get(incident_id)
        if st is None:
            return "unknown", f"no incident {incident_id}"
        if st.status == IncidentStatus.CLOSED:
            return "closed", f"{incident_id} is closed"
        if incident_id in self._remediating:
            return (
                "running",
                "MIVA is already running a plan step: approve or reject the waiting step on the SRE console",
            )
        self._remediating.add(incident_id)
        troubleshooting = self.troubleshooting
        try:
            await troubleshooting.asked_restart(incident_id, system, requested_by)
        except Exception:
            self._remediating.discard(incident_id)
            log.exception("asked-for plan not posted")
            return "unavailable", "the plan could not be posted"
        state = RemediationState(
            incident_id=incident_id, start="execute", execute=True, max_replans=0, requested_by=requested_by,
        )  # fmt: skip

        async def work() -> None:
            with bind_context(incident_id=incident_id):
                try:
                    await self.remediation.ainvoke(state)
                except Exception:
                    log.exception("asked-for restart failed")
                finally:
                    self._remediating.discard(incident_id)

        task = asyncio.create_task(work(), name=f"restart-{incident_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        await self.store.add_timeline(incident_id, "controller", f"restart of the {system} asked for by {requested_by}")
        log.info("restart asked for", extra={"incident_id": incident_id, "system": system, "by": requested_by})
        ch = st.channel or "the channel"
        return "started", f"the {system} restart on {ch} is waiting for Approve on the SRE console"

    async def start_execution(self, incident_id: str, *, requested_by: str) -> str:
        """A handoff asked the executor to run the incident's plan. Returns started | running | closed |
        unavailable (no executor) | unknown. Plans first when no plan is posted yet."""
        if self.executor is None or self.troubleshooting is None:
            return "unavailable"
        st = await self.store.get(incident_id)
        if st is None:
            return "unknown"
        if st.status == IncidentStatus.CLOSED:
            return "closed"
        if incident_id in self._remediating:
            return "running"
        ready = st.troubleshooting is not None and st.troubleshooting.status == "ready"
        state = RemediationState(
            incident_id=incident_id,
            start="execute" if ready else "plan",
            execute=True,
            max_replans=self.max_replans,
            requested_by=requested_by,
        )
        self._remediating.add(incident_id)

        async def work() -> None:
            with bind_context(incident_id=incident_id):
                try:
                    await self.remediation.ainvoke(state)
                except Exception:
                    log.exception("remediation failed")
                finally:
                    self._remediating.discard(incident_id)

        task = asyncio.create_task(work(), name=f"execute-{incident_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        await self.store.add_timeline(incident_id, "controller", f"executor requested by {requested_by}")
        log.info("execution started on request", extra={"incident_id": incident_id, "plan_ready": ready})
        return "started"

    def _start(self, incident_id: str, signal: Signal, *, hold_bridge: bool = False) -> None:
        task = asyncio.create_task(
            self.run(incident_id, signal, hold_bridge=hold_bridge), name=f"incident-{incident_id}"
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _situate(self, incident_id: str, signal: Signal) -> None:
        """T1 (no model): localise the fault over the topology and record the situation. When the detector rule had
        no fault domain and T1 is confident, the domain and owning team come from T1 (routing without a model)."""
        if self.correlator is None:
            return
        try:
            sit = await self.correlator.situate(signal, incident_id)
            before = await self.store.get(incident_id)
            prev = before.situation if before else None
            sit = both_sides(prev, sit)
            await self.store.put_section(incident_id, "situation", sit, writer="correlator")
        except Exception:  # noqa: BLE001 - T1 is an aid: the incident flow goes on without it
            log.warning("correlation failed", exc_info=True)
            return
        st = await self.store.get(incident_id)
        det = st.detection if st else None
        if det is not None and det.fault_domain is None and sit.confident and sit.fault_domain is not None:
            det = det.model_copy(update={"fault_domain": sit.fault_domain,
                                         "owning_team": self.policy.team_for(sit.fault_domain)})  # fmt: skip
            await self.store.put_section(incident_id, "detection", det, writer="controller")
        where = sit.suspected_component or "unknown"
        await self.store.add_timeline(
            incident_id, "correlator",
            f"T1 {sit.status}: {where} ({sit.fault_domain.value if sit.fault_domain else '?'}, confidence "
            f"{sit.confidence:.2f}{', confident' if sit.confident else ''})",
        )  # fmt: skip
        topo = getattr(self.correlator, "topology", None)
        moved = prev is None or (prev.suspected_component, prev.status) != (sit.suspected_component, sit.status)
        if topo is not None and sit.channel and sit.side and moved:  # once per localisation, not per alarm
            chain = topo.chain(sit.channel, sit.side.value)
            line = trace_line(sit, chain, topo.type_of, topo.probe(sit.channel, sit.side.value))
            await self.activity.note(incident_id, "correlator", line[:300], outcome="info",
                                     detail="; ".join(sit.reasons)[:600] or None)  # fmt: skip

    async def _merge(self, incident_id: str, signal: Signal) -> bool:
        """Fold a repeat / related signal into the incident. True when it calls for a re-triage."""
        st = await self.store.get(incident_id)
        if st is None or st.detection is None:
            return False
        det = st.detection
        related = signal.detector != det.rule_id
        rules = det.related_rules + ([signal.detector] if related and signal.detector not in det.related_rules else [])
        det = det.model_copy(
            update={"evidence_count": det.evidence_count + 1, "last_seen": datetime.now(UTC), "related_rules": rules}
        )
        await self.store.put_section(incident_id, "detection", det, writer="controller")
        kind = "related" if related else "repeat"
        await self.store.add_timeline(
            incident_id, "detector", f"{kind} signal {signal.detector} ({det.evidence_count})"
        )
        floor, current = signal.min_severity, (st.severity.label if st.severity else None)
        return bool(floor and current and worse(floor, current) != current)

    async def run(self, incident_id: str, signal: Signal, *, hold_bridge: bool = False) -> dict:
        """Run the graph for one incident (also callable directly, e.g. from tests or a replay)."""
        with bind_context(incident_id=incident_id):
            try:
                return await self.graph.ainvoke(
                    IncidentGraphState(incident_id=incident_id, signal=signal, hold_bridge=hold_bridge)
                )
            except Exception:
                log.exception("incident graph failed")
                await self.store.add_timeline(incident_id, "controller", "incident flow failed; see logs")
                return {}

    async def drain(self) -> None:
        """Wait for every running incident flow (tests, shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    # ------------------------------------------------------------------ learning loop
    async def on_meeting_ended(self, transcript: MeetingTranscript) -> bool:
        """The bridge call is over: summarize it in the background. False when there is no summarizer."""
        inc = transcript.incident_id
        if await self.store.get(inc) is None:
            raise UnknownIncident(inc)
        with bind_context(incident_id=inc):
            log.info(
                "bridge ended", extra={"session_id": transcript.session_id, "utterances": len(transcript.utterances)}
            )
            await self.store.add_timeline(
                inc, "controller", f"bridge ended: {len(transcript.utterances)} transcript lines"
            )
            if self.summarizer is None:
                log.warning("bridge ended but no summarizer is configured")
                return False
            task = asyncio.create_task(self._summarize(transcript), name=f"summarize-{inc}")
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return True

    async def _summarize(self, transcript: MeetingTranscript) -> None:
        assert self.summarizer is not None
        inc = transcript.incident_id
        with bind_context(incident_id=inc):
            status = await self._guard(
                inc, "summarizer", self.budgets.summarizer_s, lambda: self.summarizer.run(transcript)
            )
            st = await self.store.get(inc)
            ms = st.meeting_summary if st else None
            log.info("summarize flow finished", extra={"status": status, "summary": ms.status if ms else None})
            if status != "summarizer" and ms is not None and ms.status == "drafting":
                # timed out / crashed mid-draft: don't leave it "drafting" (that would block closing forever)
                await self.summarizer.mark_failed(inc, status.split(":", 1)[-1])

    async def approve_summary(self, incident_id: str, summary: IncidentSummary, reviewer: str) -> SummarySection:
        if self.summarizer is None:
            raise RuntimeError("no summarizer configured")
        with bind_context(incident_id=incident_id):
            section = await self.summarizer.approve(incident_id, summary, reviewer)
            st = await self.store.get(incident_id)
            if st is not None and st.status == IncidentStatus.CLOSED and st.closure is not None:
                log.info("summary approved after close: learning it now")
                await self._learn(st)  # summary arrived after the incident was closed: learn it now
            self._draft(incident_id)
        return section

    async def record_reviewed_details(self, incident_id: str, summary: IncidentSummary, reviewer: str) -> None:
        """No bridge: the SRE's reviewed details (close review) become the approved summary; the scribe drafts."""
        if self.summarizer is None:
            raise RuntimeError("no summarizer configured")
        with bind_context(incident_id=incident_id):
            await self.summarizer.record_review(incident_id, summary, reviewer)
            self._draft(incident_id)

    def _draft(self, incident_id: str) -> None:
        """The summary is approved: the scribe drafts from it in the background (drafts only, for a person)."""
        if self.scribe is None:
            return
        scribe = self.scribe

        async def work() -> None:
            with bind_context(incident_id=incident_id):
                status = await self._guard(incident_id, "scribe_agent", self.budgets.scribe_s,
                                           lambda: scribe.run(incident_id))  # fmt: skip
                st = await self.store.get(incident_id)
                if status != "scribe_agent" and st is not None and st.scribe and st.scribe.status == "drafting":
                    await scribe.mark_failed(incident_id, status.split(":", 1)[-1])

        task = asyncio.create_task(work(), name=f"scribe-{incident_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self, incident_id: str, closed_by: str, resolution_note: str | None = None) -> IncidentState:
        with bind_context(incident_id=incident_id):
            async with self._lock:
                st = await self.store.get(incident_id)
                if st is None:
                    raise UnknownIncident(incident_id)
                if st.status == IncidentStatus.CLOSED:
                    log.warning("close refused: already closed", extra={"closed_by": closed_by})
                    raise CloseRefused("incident is already closed")
                ms = st.meeting_summary
                if ms is not None and ms.status in ("drafting", "pending_review"):
                    log.warning("close refused: summary waiting for review", extra={"summary": ms.status})
                    raise CloseRefused("the meeting summary is waiting for review: approve it first")
                note = (resolution_note or "").strip() or None
                await self.store.put_section(
                    incident_id,
                    "closure",
                    ClosureSection(closed_by=closed_by, resolution_note=note),
                    writer="controller",
                )
                await self.store.set_status(incident_id, IncidentStatus.CLOSED)
                await self.store.add_timeline(incident_id, "controller", f"closed by {closed_by}")
            if self.correlator is not None:
                await self.correlator.clear(incident_id)  # its alarm episodes end with it
            st = await self.store.get(incident_id)
            assert st is not None
            log.info("incident closed", extra={"closed_by": closed_by, "note": note is not None})
            if await self._close_ticket(st, closed_by, note):
                assert st.closure is not None
                done = st.closure.model_copy(update={"ticket_closed": True})
                await self.store.put_section(incident_id, "closure", done, writer="controller")
                st = await self.store.get(incident_id)
                assert st is not None
            return await self._learn(st)

    async def _close_ticket(self, st: IncidentState, closed_by: str, note: str | None) -> bool:
        """The incident is closed: so is its ticket, with a last comment. A failure never undoes the close: it is on
        the timeline (the watcher stops looking at a closed incident: close the ticket in its system by hand)."""
        if self.tickets is None or st.ticket is None:
            return False
        text = f"MIVA: incident {st.incident_id} closed by {closed_by}." + (f" Resolution: {note}" if note else "")
        try:
            await self.tickets.close(st.incident_id, st.ticket.ticket_id, text)
        except Exception as e:  # noqa: BLE001
            log.warning("ticket close failed", extra={"ticket_id": st.ticket.ticket_id, "error": type(e).__name__})
            await self.store.add_timeline(st.incident_id, "controller", f"ticket {st.ticket.ticket_id} not closed")
            return False
        await self.store.add_timeline(st.incident_id, "controller", f"ticket {st.ticket.ticket_id} closed")
        return True

    async def _send_to_knowledge(self, st: IncidentState) -> None:
        """The learning loop on the graph (knowledge ingestion service): known issue -> the learned incident is
        linked to this channel; new issue -> its facts go to the graph and its description is embedded. Each step is
        narrated on MIVA's activity feed (agent `learning_loop`, built by code). A failure never stops the close."""
        assert self.knowledge is not None
        iid, who = st.incident_id, LEARNING
        rec = to_incident_record(st)
        what = " ".join(x for x in (", ".join(rec.systems), "/".join(rec.symptoms)) if x) or "this issue"
        await self.activity.note(iid, who, f"learning from the closed incident: has {what} been seen before?",
                                 outcome="running")  # fmt: skip
        try:
            out = await self.knowledge.learn_incident(rec)
        except Exception as e:  # noqa: BLE001
            log.warning("knowledge ingestion failed", extra={"error": f"{type(e).__name__}: {e}"[:200]})
            await self.store.add_timeline(iid, "controller", "knowledge ingestion failed (see logs)")
            await self.activity.note(iid, who, "learning failed: the knowledge service did not answer",
                                     outcome="failed", detail=type(e).__name__)  # fmt: skip
            return
        found = ", ".join(f"{k} {v}" for k, v in out.facts.items() if k in ("channel", "system", "symptoms", "ticket"))
        if out.decision == "known" and out.same_as is not None:
            k = out.same_as
            before = [c for c in k.channels if c != rec.channel] or k.channels
            await self.activity.note(
                iid, who, f"same issue as {k.incident_id} on {', '.join(before) or 'another channel'}: "
                f"{k.short_description[:90]}", outcome="info", detail=f"this time: {found}"[:600],
            )  # fmt: skip
            linked = f"{k.incident_id} now AFFECTS {out.channel_linked}" if out.channel_linked else (
                f"{k.incident_id} already AFFECTS {rec.channel}")  # fmt: skip
            await self.activity.note(
                iid, who, f"graph updated: {linked}; {iid} RECURRENCE_OF {k.incident_id}; nothing new to embed",
                outcome="ok", detail=f"seen {k.occurrences} times on {', '.join(k.channels)}"[:600],
            )  # fmt: skip
            await self.store.add_timeline(iid, "controller", f"learning loop: same issue as {k.incident_id} (linked)")
            return
        await self.activity.note(iid, who, f"{'new issue' if out.decision == 'new' else 'learned before'}: "
                                 f"extracted {found or 'its details'}", outcome="info",
                                 detail="; ".join(f"{a}: {b}" for a, b in out.facts.items())[:600])  # fmt: skip
        await self.activity.note(iid, who, "graph updated: " + ", ".join(out.graph[:6])[:240], outcome="info",
                                 detail="\n".join(out.graph)[:600])  # fmt: skip
        await self.activity.note(
            iid, who, f"learned: {out.chunks} chunks embedded and tied to {iid}; the next time this issue happens, "
            "on any channel, MIVA plans from it", outcome="ok",
        )  # fmt: skip
        await self.store.add_timeline(iid, "controller", f"learning loop: {out.decision} issue, {out.chunks} chunks")

    async def _learn(self, st: IncidentState) -> IncidentState:
        """Closed incident -> incident knowledge (only what a person reviewed) -> archive (database)."""
        assert st.closure is not None
        ms = st.meeting_summary
        reviewed = (ms is not None and ms.status == "approved") or st.closure.resolution_note is not None
        if not reviewed:
            await self.store.add_timeline(
                st.incident_id, "controller", "not learned: no reviewed summary or closing note"
            )
            log.info("incident not learned: nothing reviewed by a person")
        elif self.incidents is None:
            log.warning("incident knowledge not configured: closed incident not learned")
        else:
            try:
                await self.incidents.ingest(to_past_incident(st))
                await self.store.put_section(
                    st.incident_id, "closure", st.closure.model_copy(update={"learned": True}), writer="controller"
                )
                await self.store.add_timeline(st.incident_id, "controller", "added to incident knowledge")
                approved = ms is not None and ms.status == "approved"
                log.info("incident added to knowledge", extra={"approved_summary": approved})
            except Exception:  # noqa: BLE001 - the incident is closed either way; say it wasn't learned
                log.exception("incident knowledge ingest failed")
                await self.store.add_timeline(st.incident_id, "controller", "learning failed; see logs")
        if reviewed and self.knowledge is not None:
            await self._send_to_knowledge(st)
        final = await self.store.get(st.incident_id)
        assert final is not None
        try:
            await self.archive.save(final)
        except Exception:  # noqa: BLE001 - history is best effort; the live state is in Redis
            log.warning("archive save failed", exc_info=True)
        log.info("closed incident recorded", extra={"learned": bool(final.closure and final.closure.learned)})
        return final

    # ------------------------------------------------------------------ nodes
    def _nodes(self) -> AgentNodes:
        return AgentNodes(
            classify=self._classify,
            route=self._route,
            alert=self._alert,
            meeting_manager=self._meeting,
            troubleshooting_agent=self._troubleshooting,
            caller_agent=self._caller,
            finalize=self._finalize,
        )

    async def _guard(self, incident_id: str, name: str, budget_s: float, work: Callable[[], Awaitable]) -> str:
        started = datetime.now(UTC)
        await self.store.set_agent(incident_id, name, AgentRun(status="running", started_at=started))
        log.info("agent started", extra={"agent": name, "budget_s": budget_s})
        who = DISPLAY.get(name, name)
        if name != "executor_agent":  # the executor narrates its own steps
            await self.activity.note(incident_id, who, STARTING.get(name, "started"), outcome="running")
        status, error = "done", None
        try:
            result = await asyncio.wait_for(work(), budget_s)
            if getattr(result, "status", None) == "failed":  # it ran, but its job did not get done
                status, error = "failed", getattr(result, "error", None) or "failed"
        except TimeoutError:
            status, error = "timed_out", f"over {budget_s:g} s"
        except Exception as e:  # noqa: BLE001 - recorded on the incident; the other agents carry on
            log.exception("agent failed", extra={"agent": name})
            status, error = "failed", f"{type(e).__name__}: {str(e)[:200]}"
        await self.store.set_agent(
            incident_id,
            name,
            AgentRun(status=status, started_at=started, finished_at=datetime.now(UTC), error=error),
        )
        ms = round((datetime.now(UTC) - started).total_seconds() * 1000)
        (log.info if status == "done" else log.warning)(
            "agent finished", extra={"agent": name, "status": status, "ms": ms, "error": error}
        )
        if status != "done":
            await self.store.add_timeline(incident_id, "controller", f"{name} {status}: {error}")
        if status != "done" or name != "executor_agent":
            summary = (
                await self._did(incident_id, name, result)
                if status == "done"
                else (f"{status.replace('_', ' ')}: {error}")
            )
            await self.activity.note(incident_id, who, summary, outcome="ok" if status == "done" else "failed")
        return f"{name}:{status}" if status != "done" else name

    async def _did(self, incident_id: str, name: str, result: object) -> str:
        """What the agent did, for the feed (code-built from the state it wrote; never model text)."""
        st = await self.store.get(incident_id)
        if st is None:
            return "finished"
        if name == "meeting_manager" and st.bridge is not None:
            b = st.bridge
            shared = next((e.event for e in reversed(st.timeline) if e.event.startswith("sharing the bridge")), None)
            if b.status == "ready":
                joining = "; MIVA joining" if b.miva_joined else ""
                return shared or f"bridge created, {len(b.invitees)} invited{joining}"
            return {"awaiting_approval": "bridge waiting for approval"}.get(b.status, f"bridge {b.status}: {b.error}")
        if name == "troubleshooting_agent" and st.troubleshooting is not None:
            ts = st.troubleshooting
            if ts.status == "ready" and ts.plan is not None and ts.plan.summary.startswith("Known issue:"):
                return f"known issue, learned before: {ts.plan.summary[len('Known issue: ') :]}"[:300]
            if ts.status == "ready" and ts.plan is not None:
                src = f" from {ts.plan.citations[0]}" if ts.plan.citations else ""
                return f"created the plan: {len(ts.plan.steps)} steps{src} (confidence {ts.plan.confidence})"
            if ts.status == "findings" and ts.findings is not None:
                f = ts.findings
                return f"no plan (not enough documents): {len(f.findings)} findings, {len(f.not_found)} not found"
            return f"troubleshooting {ts.status}"
        if name == "alert_notifier" and st.alert is not None:
            a = st.alert
            return f"alerted the SRE console ({a.level}{', with sound' if a.sound else ''})"
        if name == "caller_agent":
            detail = getattr(result, "detail", None)
            return f"on-call call placed: {detail}"[:300] if detail else "on-call call placed"
        if name == "router_agent" and st.detection is not None and st.detection.owning_team is not None:
            return f"routed to {st.detection.owning_team.value}"
        if name == "summarizer":
            return "summary drafted: waiting for the SRE's review"
        return "finished"

    async def _route(self, s: IncidentGraphState) -> dict:
        """Which team owns the incident, before the bridge and the call ladder read it. A domain the rule or a
        confident T1 named is only recorded (no model); otherwise the router agent judges it. A settled routing is
        never redone; one that needs review is judged again when new information re-triages the incident."""
        st = await self.store.get(s.incident_id)
        det = st.detection if st else None
        if st is None or det is None or (det.routing is not None and not det.routing.needs_review):
            return {"trail": ["route"]}
        if det.fault_domain is not None and det.routing is None:
            source = "rule" if det.signal.fault_domain is not None else "t1"
            verdict = RoutingVerdict(domain=det.fault_domain, team=det.owning_team or self.policy.team_for(
                det.fault_domain), source=source, row="rule" if source == "rule" else "t1_confident")  # fmt: skip
        elif self.router is None:
            return {"trail": ["route"]}
        else:
            router, situation = self.router, st.situation
            box: list[RoutingVerdict] = []

            async def work() -> RoutingVerdict:
                box.append(await router.route(s.signal, situation))
                return box[-1]

            await self._guard(s.incident_id, "router_agent", self.budgets.router_s, work)
            if not box:  # failed / over budget: the fallback team stands, for a person to confirm
                box.append(RoutingVerdict(team=det.owning_team or self.policy.fallback_team, source="fallback",
                                          row="router_failed", needs_review=True))  # fmt: skip
            verdict = box[-1]
        latest = await self.store.get(s.incident_id)  # a merge may have touched the section meanwhile
        cur = latest.detection if latest and latest.detection else det
        if cur.fault_domain is not None and verdict.source not in ("rule", "t1") and cur.routing is None:
            return {"trail": ["route"]}  # T1 got there first: its domain stands
        update: dict = {"routing": verdict, "owning_team": verdict.team}
        if verdict.domain is not None:
            update["fault_domain"] = verdict.domain
        await self.store.put_section(s.incident_id, "detection", cur.model_copy(update=update), writer="controller")
        if verdict.source not in ("rule", "t1"):
            where = verdict.domain.value if verdict.domain else "domain unknown"
            note = f"routed to {verdict.team.value} ({where}; {verdict.source}, {verdict.row})" + (
                " needs review" if verdict.needs_review else ""
            )
            await self.store.add_timeline(s.incident_id, "controller", note[:300])
        return {"trail": ["route"]}

    async def _classify(self, s: IncidentGraphState) -> dict:
        before = await self.store.get(s.incident_id)
        verdict = await self.classifier.classify(s.signal)
        if before and before.severity and worse(before.severity.label, verdict.label) == before.severity.label:
            verdict = before.severity  # a re-triage never lowers severity
        else:
            await self.store.put_section(s.incident_id, "severity", verdict, writer="controller")
        actions = self.policy.actions(verdict.label)
        log.info(
            "incident triaged",
            extra={
                "severity": verdict.label.value,
                "source": verdict.source,
                "row": verdict.row,
                "needs_review": verdict.needs_review,
                "retriage": bool(before and before.severity),
            },
        )
        already = set(before.agents) if before else set()
        branches = [
            b
            for b in actions.branches()
            if (b != "meeting_manager" or self.meeting)
            and (b != "troubleshooting_agent" or self.troubleshooting)
            and (b != "caller_agent" or self.caller)
            and AGENT_OF[b] not in already  # re-triage: never a second bridge, plan or call
            # provisional (duplicate question open): no bridge and no phone call until a person confirms
            and not (b in ("meeting_manager", "caller_agent") and s.hold_bridge)
        ]
        await self.store.set_status(
            s.incident_id, IncidentStatus.ESCALATED if actions.bridge else IncidentStatus.TRIAGED
        )
        note = f"{verdict.label.value} ({verdict.source}, {verdict.row})" + (
            " needs review" if verdict.needs_review else ""
        )
        await self.store.add_timeline(
            s.incident_id, "controller", f"severity {note}; starting {', '.join(branches) or 'nothing'}"
        )
        started = [DISPLAY.get(AGENT_OF[b], b) for b in branches]
        await self.activity.note(
            s.incident_id,
            SYSTEM,
            f"rated {verdict.label.value} ({verdict.source}); starting {', '.join(started) or 'nothing'}",
            detail=verdict.row,
        )
        return {"verdict": verdict, "branches": branches, "alert_level": actions.alert, "trail": ["classify"]}

    async def _alert(self, s: IncidentGraphState) -> dict:
        level = s.alert_level or "warning"
        name = await self._guard(
            s.incident_id, "alert_notifier", self.budgets.alert_s, lambda: self.alerts.run(s.incident_id, level)
        )
        return {"trail": [name]}

    async def _meeting(self, s: IncidentGraphState) -> dict:
        assert self.meeting is not None
        name = await self._guard(
            s.incident_id, "meeting_manager", self.budgets.meeting_s, lambda: self.meeting.run(s.incident_id)
        )
        return {"trail": [name]}

    async def _caller(self, s: IncidentGraphState) -> dict:
        assert self.caller is not None
        caller = self.caller
        name = await self._guard(
            s.incident_id, "caller_agent", self.budgets.caller_s, lambda: caller.run(s.incident_id)
        )
        return {"trail": [name]}

    async def _troubleshooting(self, s: IncidentGraphState) -> dict:
        """The troubleshooting branch: the remediation graph (plan -> executor -> re-plan)."""
        assert self.troubleshooting is not None
        execute = (
            self.executor is not None
            and self.execute_plans
            and s.verdict is not None
            and self.policy.actions(s.verdict.label).execute
        )
        if s.incident_id in self._remediating:
            return {"trail": ["troubleshooting_agent:already_running"]}
        self._remediating.add(s.incident_id)
        try:
            out = await self.remediation.ainvoke(
                RemediationState(incident_id=s.incident_id, execute=execute, max_replans=self.max_replans)
            )
        finally:
            self._remediating.discard(s.incident_id)
        return {"trail": out.get("trail", [])}

    # ------------------------------------------------------------------ remediation nodes
    async def _plan_ready(self, incident_id: str) -> bool:
        st = await self.store.get(incident_id)
        return bool(st and st.troubleshooting and st.troubleshooting.status == "ready")

    async def _r_plan(self, s: RemediationState) -> dict:
        assert self.troubleshooting is not None
        name = await self._guard(
            s.incident_id,
            "troubleshooting_agent",
            self.budgets.troubleshooting_s,
            lambda: self.troubleshooting.run(s.incident_id),
        )
        return {"plan_ready": await self._plan_ready(s.incident_id), "trail": [name]}

    async def _r_replan(self, s: RemediationState) -> dict:
        assert self.troubleshooting is not None
        before = await self.store.get(s.incident_id)
        rev = before.troubleshooting.revision if before and before.troubleshooting else 0
        name = await self._guard(
            s.incident_id,
            "troubleshooting_agent",
            self.budgets.troubleshooting_s,
            lambda: self.troubleshooting.replan(s.incident_id),
        )
        after = await self.store.get(s.incident_id)
        new = bool(after and after.troubleshooting and after.troubleshooting.revision > rev)
        return {
            "plan_ready": new and await self._plan_ready(s.incident_id),
            "replans": s.replans + 1,
            "trail": [f"re{name}"],
        }

    async def _r_execute(self, s: RemediationState) -> dict:
        assert self.executor is not None
        executor = self.executor
        name = await self._guard(
            s.incident_id,
            "executor_agent",
            self.budgets.executor_s,
            lambda: executor.run(s.incident_id, requested_by=s.requested_by, resume=s.resume),
        )
        st = await self.store.get(s.incident_id)
        ex = st.execution if st else None
        if ex is not None and ex.status in ("running", "waiting_approval"):  # timed out / crashed mid-run
            ex = await executor.abandon(s.incident_id, name.split(":", 1)[-1])
        return {"outcome": ex.status if ex else "failed", "trail": [name]}

    async def _finalize(self, s: IncidentGraphState) -> dict:
        st = await self.store.get(s.incident_id)
        log.info("incident flow finished", extra={"trail": s.trail})
        if st is not None:
            try:
                await self.archive.save(st)
            except Exception:  # noqa: BLE001 - history is best effort; the live state is in Redis
                log.warning("archive save failed", exc_info=True)
        return {"trail": ["finalize"]}
