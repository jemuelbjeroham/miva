"""Incident controller: the one place that decides what happens to an incident (deterministic code).

on_signal(signal):
    an incident is open for (rule, channel)          -> merge the repeat signal into it
    an incident opened recently on the same channel  -> merge it as a related signal (one fault, one incident);
                                                        if its rule floor is worse, re-triage and start only the
                                                        agents that have not run yet (e.g. alert + bridge)
    otherwise                                        -> open it in the state store and run the graph:
        classify (Jev severity) -> policy says what to start -> alert | meeting_manager | troubleshooting_agent
        in parallel, each under its own time budget -> finalize (archive)
Every agent run is recorded in the state (`agents.<name>`: running / done / failed / timed_out). A failing
agent never stops the others.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from miva_contracts import IncidentStatus, Signal
from miva_contracts.incident import AgentRun, DetectionSection
from miva_observability import bind_context, get_logger

from ..agents.meeting_manager import MeetingManager
from ..agents.troubleshooting_agent import TroubleshootingAgent
from ..classifiers.severity import SeverityClassifier, worse
from ..graph import AgentNodes, IncidentGraphState, build_graph
from ..notify.alerts import AlertNotifier
from ..state.archive import IncidentArchive
from ..state.store import StateStore
from .policy import Policy

log = get_logger(__name__)


# graph branch -> the agent name it records in the state
AGENT_OF = {
    "alert": "alert_notifier",
    "meeting_manager": "meeting_manager",
    "troubleshooting_agent": "troubleshooting_agent",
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
        budgets: Budgets = Budgets(),
    ) -> None:
        self.store, self.classifier, self.policy = store, classifier, policy
        self.alerts, self.meeting, self.troubleshooting = alerts, meeting, troubleshooting
        self.archive, self.budgets = archive, budgets
        self.graph = build_graph(self._nodes())
        self._tasks: set[asyncio.Task] = set()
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
        self._start(st.incident_id, signal)
        return SignalOutcome(st.incident_id, merged=False)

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
        assert self.troubleshooting is not None
        name = await self._guard(
            s.incident_id,
            "troubleshooting_agent",
            self.budgets.troubleshooting_s,
            lambda: self.troubleshooting.run(s.incident_id),
        )
        return {"trail": [name]}

    async def _finalize(self, s: IncidentGraphState) -> dict:
        st = await self.store.get(s.incident_id)
        log.info("incident flow finished", extra={"trail": s.trail})
        if st is not None:
            try:
                await self.archive.save(st)
            except Exception:  # noqa: BLE001 - history is best effort; the live state is in Redis
                log.warning("archive save failed", exc_info=True)
        return {"trail": ["finalize"]}
