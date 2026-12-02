"""Incident controller: the one place that decides what happens to an incident (deterministic code).

on_signal(signal):
    an incident is open for (rule, channel)          -> merge the repeat signal into it
    an incident opened recently on the same channel  -> merge it as a related signal (one fault, one incident);
                                                        if its rule floor is worse, re-triage and start only the
                                                        agents that have not run yet (e.g. alert + bridge)
    otherwise                                        -> open it in the state store and run the graph:
        classify (Jev severity) -> policy says what to start -> alert | meeting_manager | troubleshooting_agent
        in parallel, each under its own time budget -> finalize (archive)
        troubleshooting_agent = the remediation graph: plan -> executor runs it (if severity.yaml `execute`)
            -> handed back (a step failed / not as expected) -> re-plan -> executor ... (at most max_replans)
Every agent run is recorded in the state (`agents.<name>`: running / done / failed / timed_out) and in MIVA's
activity feed (the SRE console's live view). A failing agent never stops the others.

start_execution(id, by): a handoff asked the executor to run the incident's plan (or to plan first if none is
posted). One remediation at a time per incident; every action still waits for a person's approval.

Learning loop (also decided here):
    on_meeting_ended(transcript)  -> summarizer drafts the summary (pending_review) under its time budget
    approve_summary(id, text, by) -> the SRE's reviewed text is stored; on a closed incident it is learned now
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

from miva_contracts import IncidentStatus, Signal
from miva_contracts.incident import (
    AgentRun,
    ClosureSection,
    DetectionSection,
    IncidentState,
    IncidentSummary,
    MeetingTranscript,
    SummarySection,
)
from miva_observability import bind_context, get_logger

from ..activity.feed import Activity, NullActivity
from ..agents.executor_agent import ExecutorAgent
from ..agents.meeting_manager import MeetingManager
from ..agents.summarizer import Summarizer
from ..agents.troubleshooting_agent import TroubleshootingAgent
from ..classifiers.severity import SeverityClassifier, worse
from ..clients.knowledge import KnowledgeIngestion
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
}

# agent -> how MIVA's activity feed names it
DISPLAY = {
    "alert_notifier": "Alert",
    "meeting_manager": "Meeting",
    "troubleshooting_agent": "Troubleshooting",
    "executor_agent": "Executor",
    "summarizer": "Summarizer",
}


@dataclass(frozen=True)
class SignalOutcome:
    incident_id: str
    merged: bool


@dataclass(frozen=True)
class Budgets:
    alert_s: float = 5.0
    meeting_s: float = 60.0
    troubleshooting_s: float = 90.0
    summarizer_s: float = 90.0
    executor_s: float = 1200.0  # a whole plan run, approvals included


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
    ) -> None:
        self.store, self.classifier, self.policy = store, classifier, policy
        self.alerts, self.meeting, self.troubleshooting = alerts, meeting, troubleshooting
        self.archive, self.budgets = archive, budgets
        self.summarizer, self.incidents, self.knowledge = summarizer, incidents, knowledge
        self.executor, self.activity = executor, activity or NullActivity()
        self.execute_plans, self.max_replans = execute_plans, max_replans
        self.graph = build_graph(self._nodes())
        self.remediation = build_remediation_graph(
            RemediationNodes(plan=self._r_plan, execute=self._r_execute, replan=self._r_replan)
        )
        self._tasks: set[asyncio.Task] = set()
        self._remediating: set[str] = set()  # incidents with a remediation running (one at a time)
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ entry
    async def on_signal(self, signal: Signal) -> SignalOutcome:
        async with self._lock:  # one decision at a time: two repeats must not open two incidents
            existing = await self.store.find_open(signal.detector, signal.channel)
            if existing is None and signal.channel:
                existing = await self.store.find_open_on_channel(signal.channel)
            if existing:
                retriage = await self._merge(existing, signal)
                log.info(
                    "signal merged into open incident",
                    extra={"incident_id": existing, "detector": signal.detector, "retriage": retriage},
                )
                if retriage:
                    self._start(existing, signal)
                return SignalOutcome(existing, merged=True)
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
            extra={"incident_id": st.incident_id, "detector": signal.detector, "channel": signal.channel, "team": team},
        )
        await self.activity.note(
            st.incident_id, "Controller", f"incident opened on {signal.channel or 'the estate'} ({signal.detector})"
        )
        self._start(st.incident_id, signal)
        return SignalOutcome(st.incident_id, merged=False)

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
                await self._guard(incident_id, "meeting_manager", budget, lambda: meeting.run(incident_id))

        task = asyncio.create_task(work(), name=f"bridge-{incident_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        log.info("bridge started on request", extra={"incident_id": incident_id, "requested_by": requested_by})
        return task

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

    def _start(self, incident_id: str, signal: Signal) -> None:
        task = asyncio.create_task(self.run(incident_id, signal), name=f"incident-{incident_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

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

    async def run(self, incident_id: str, signal: Signal) -> dict:
        """Run the graph for one incident (also callable directly, e.g. from tests or a replay)."""
        with bind_context(incident_id=incident_id):
            try:
                return await self.graph.ainvoke(IncidentGraphState(incident_id=incident_id, signal=signal))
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
        return section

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
            st = await self.store.get(incident_id)
            assert st is not None
            log.info("incident closed", extra={"closed_by": closed_by, "note": note is not None})
            return await self._learn(st)

    async def _send_to_knowledge(self, st: IncidentState) -> None:
        """The knowledge ingestion service (graph + vector collections). Separate from the local memory above: a
        failure here never stops the close, it is logged and shown on the timeline."""
        assert self.knowledge is not None
        try:
            run = await self.knowledge.ingest_incident(to_incident_record(st))
            chunks = sum(run.chunks.values())
            await self.store.add_timeline(
                st.incident_id, "controller", f"sent to knowledge ingestion ({run.status}, {chunks} chunks)"
            )
        except Exception as e:  # noqa: BLE001
            log.warning("knowledge ingestion failed", extra={"error": f"{type(e).__name__}: {e}"[:200]})
            await self.store.add_timeline(st.incident_id, "controller", "knowledge ingestion failed (see logs)")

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
            alert=self._alert,
            meeting_manager=self._meeting,
            troubleshooting_agent=self._troubleshooting,
            finalize=self._finalize,
        )

    async def _guard(self, incident_id: str, name: str, budget_s: float, work: Callable[[], Awaitable]) -> str:
        started = datetime.now(UTC)
        await self.store.set_agent(incident_id, name, AgentRun(status="running", started_at=started))
        log.info("agent started", extra={"agent": name, "budget_s": budget_s})
        who = DISPLAY.get(name, name)
        if name != "executor_agent":  # the executor narrates its own steps
            await self.activity.note(incident_id, who, "started", outcome="running")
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
            summary = "finished" if status == "done" else f"{status.replace('_', ' ')}: {error}"
            await self.activity.note(incident_id, who, summary, outcome="ok" if status == "done" else "failed")
        return f"{name}:{status}" if status != "done" else name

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
            and AGENT_OF[b] not in already  # re-triage: never a second bridge or a second plan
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
            "Triage",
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
            lambda: executor.run(s.incident_id, requested_by=s.requested_by),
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
