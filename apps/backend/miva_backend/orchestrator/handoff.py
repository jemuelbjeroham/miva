"""Handoff desk: a console agent hands a request to another MIVA agent (POST /handoff, MCP `handoff`).

    route = HandoffRouter (Jev judgments -> routing table in code)
    incident = the one named (if open), else the newest open incident on the channel
    troubleshooting_agent:
        incident with a posted plan  -> that plan (answered; nothing re-run)
        otherwise                    -> advice from the troubleshooting agent (answered; nothing written)
    executor_agent:
        no open incident             -> refused: report it first (report_incident)
        otherwise                    -> controller.start_execution (started): plans first if no plan is posted;
                                        checks run at once, every action waits for approval on the SRE console
    no target                        -> no_route: the talking agent answers itself

Code picks the incident and what runs; the request text only feeds the router's questions.
"""

from __future__ import annotations

from miva_contracts import IncidentStatus
from miva_contracts.handoff import HandoffRequest, HandoffResult
from miva_contracts.incident import IncidentState, TroubleshootAdvice
from miva_observability import bind_context, get_logger

from ..activity.feed import Activity, NullActivity
from ..agents.troubleshooting_agent import TroubleshootingAgent
from ..classifiers.handoff import HandoffRouter
from ..operator.lookup import open_incidents
from ..state.store import StateStore
from .controller import IncidentController

log = get_logger(__name__)
NAMES = {"troubleshooting_agent": "the troubleshooting agent", "executor_agent": "the executor"}


class HandoffDesk:
    def __init__(
        self,
        router: HandoffRouter,
        store: StateStore,
        controller: IncidentController,
        troubleshooting: TroubleshootingAgent,
        activity: Activity | None = None,
    ) -> None:
        self.router, self.store, self.controller, self.troubleshooting = router, store, controller, troubleshooting
        self.activity = activity or NullActivity()

    async def _incident(self, req: HandoffRequest) -> IncidentState | None:
        if req.incident_id:
            st = await self.store.get(req.incident_id)
            if st is not None and st.status != IncidentStatus.CLOSED:
                return st
        if req.channel:
            found = await open_incidents(self.store, req.channel.upper())
            return found[0] if found else None
        return None

    async def handle(self, req: HandoffRequest) -> HandoffResult:
        out = await self._handle(req)
        log.info(
            "handoff handled",
            extra={
                "incident_id": out.incident_id,
                "target": out.route.target,
                "source": out.route.source,
                "row": out.route.row,
                "status": out.status,
                "chars": len(req.text),
            },
        )
        return out

    async def _handle(self, req: HandoffRequest) -> HandoffResult:
        route = await self.router.route(req)
        st = await self._incident(req)
        inc = st.incident_id if st else None
        sev = st.severity.label if st and st.severity else None
        with bind_context(incident_id=inc):
            if route.target is None:
                return HandoffResult(
                    route=route,
                    status="no_route",
                    detail="No MIVA agent fits this request: answer it yourself or use one of your tools.",
                    incident_id=inc,
                )
            await self.activity.note(
                inc,
                "miva_system",
                f"{req.requested_by} -> {NAMES[route.target]}",
                detail=f"{route.source}: {route.row}",
            )
            if route.target == "executor_agent":
                return await self._execute(req, route, st)
            return await self._advise(req, route, st, sev)

    async def _advise(self, req, route, st: IncidentState | None, sev) -> HandoffResult:
        ts = st.troubleshooting if st else None
        if st is not None and ts is not None and ts.status == "ready" and ts.plan is not None:
            rev = f" (revision {ts.revision})" if ts.revision else ""
            ex = st.execution
            running = f" The executor is {ex.status.replace('_', ' ')} on it." if ex else ""
            return HandoffResult(
                route=route,
                status="answered",
                detail=f"Incident {st.incident_id} already has a plan{rev}: {len(ts.plan.steps)} steps.{running}",
                incident_id=st.incident_id,
                severity=sev,
                advice=TroubleshootAdvice(plan=ts.plan, source="incident", evidence=ts.evidence),
            )
        channel = req.channel or (st.channel if st else None)
        advice = await self.troubleshooting.advise(req.text, channel)
        detail = (
            f"Plan from the troubleshooting agent ({advice.source}): {len(advice.plan.steps)} steps. Advice only."
            if advice.plan
            else "The troubleshooting agent found no plan (no model and no matching runbook)."
        )
        return HandoffResult(
            route=route,
            status="answered",
            detail=detail,
            incident_id=st.incident_id if st else None,
            severity=sev,
            advice=advice,
        )

    async def _execute(self, req, route, st: IncidentState | None) -> HandoffResult:
        if st is None:
            return HandoffResult(
                route=route,
                status="refused",
                detail="Running a plan needs an open incident: report the issue first (report_incident).",
            )
        sev = st.severity.label if st.severity else None
        outcome = await self.controller.start_execution(st.incident_id, requested_by=req.requested_by)
        detail = {
            "started": (
                f"The executor is working on incident {st.incident_id}"
                + ("" if st.troubleshooting and st.troubleshooting.status == "ready" else " (planning first)")
                + ": checks run now, and each action waits for approval on the SRE console."
            ),
            "running": f"The executor is already working on incident {st.incident_id}.",
            "closed": f"Incident {st.incident_id} is closed.",
            "unavailable": "The executor is not available on this MIVA backend.",
            "unknown": f"Incident {st.incident_id} was not found.",
        }[outcome]
        log.info("handoff to the executor", extra={"incident_id": st.incident_id, "outcome": outcome})
        return HandoffResult(
            route=route,
            status="started" if outcome == "started" else "refused",
            detail=detail,
            incident_id=st.incident_id,
            severity=sev,
        )
