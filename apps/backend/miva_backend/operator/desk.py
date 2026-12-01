"""Operator desk: a voice report from the console becomes an incident and a ticket (deterministic orchestration).

submit(report):
    report -> Signal (reports.py) -> controller.on_signal: opens an incident, or joins the one open on the channel
      (joined: the controller re-assesses it with the report; severity never drops)
    wait up to `triage_wait_s` for the severity (Jev), so the ticket gets the right priority
    ticket desk: reuse the ticket for the same issue, or raise a new one linking the channel's other open tickets
report_incident(report):  (SRE console: no ticket; the SRE raises one separately if they want)
    report -> Signal -> controller.on_signal (same as above) -> wait for Jev's severity -> what was started
open_bridge(channel):
    no open incident on the channel -> "no_incident" (raise a ticket first)
    it already has a bridge         -> "exists" (never a second bridge)
    otherwise                       -> the controller starts the meeting manager; wait up to `bridge_wait_s`
                                       for it: "ready" (with the Meet link), "failed" (with the reason, e.g.
                                       Calendar not set up) or, still working, "creating"
    The caller is told what really happened: a bridge that failed is never reported as on its way.
"""

from __future__ import annotations

import asyncio
import contextlib
import time

from miva_contracts.incident import IncidentReport, IncidentReportOutcome, IncidentState
from miva_contracts.operator import BridgeRequest, BridgeResult, OperatorReport, ReportOutcome
from miva_observability import bind_context, get_logger

from ..orchestrator.controller import IncidentController
from ..state.store import StateStore
from ..tickets.desk import TicketDesk
from .lookup import open_incidents
from .reports import incident_report_to_signal, report_to_signal

log = get_logger(__name__)


class OperatorDesk:
    def __init__(
        self,
        store: StateStore,
        controller: IncidentController,
        tickets: TicketDesk,
        *,
        triage_wait_s: float = 8.0,
        bridge_wait_s: float = 20.0,
        poll_s: float = 0.1,
    ) -> None:
        self.store, self.controller, self.tickets = store, controller, tickets
        self.triage_wait_s, self.bridge_wait_s, self.poll_s = triage_wait_s, bridge_wait_s, poll_s

    async def _triaged(self, incident_id: str) -> IncidentState | None:
        deadline = time.monotonic() + self.triage_wait_s
        while True:
            st = await self.store.get(incident_id)
            if st is None or st.severity is not None or time.monotonic() >= deadline:
                return st
            await asyncio.sleep(self.poll_s)

    async def submit(self, report: OperatorReport) -> ReportOutcome:
        t0 = time.perf_counter()
        signal = report_to_signal(report)
        outcome = await self.controller.on_signal(signal)
        with bind_context(incident_id=outcome.incident_id):
            if outcome.merged:
                self.controller.reassess(outcome.incident_id, signal)
            await self.store.add_timeline(
                outcome.incident_id, "operator_desk", f"operator report from {report.reported_by}"
            )
            st = await self._triaged(outcome.incident_id)
            if st is not None and st.severity is None:
                log.warning("triage not finished in time: ticket raised without severity")
            section = await self.tickets.raise_for(outcome.incident_id, report)
            result = ReportOutcome(
                incident_id=outcome.incident_id,
                merged=outcome.merged,
                severity=st.severity.label if st and st.severity else None,
                ticket_id=section.ticket_id,
                ticket_url=section.url,
                ticket_reused=section.reused,
                related_tickets=section.related,
                match_score=section.match_score,
            )
            log.info(
                "operator report handled",
                extra={
                    "merged": result.merged,
                    "severity": result.severity,
                    "ticket_id": result.ticket_id,
                    "reused": result.ticket_reused,
                    "ms": round((time.perf_counter() - t0) * 1000),
                },
            )
            return result

    async def report_incident(self, report: IncidentReport) -> IncidentReportOutcome:
        signal = incident_report_to_signal(report)
        outcome = await self.controller.on_signal(signal)
        with bind_context(incident_id=outcome.incident_id):
            if outcome.merged:
                self.controller.reassess(outcome.incident_id, signal)
            await self.store.add_timeline(outcome.incident_id, "sre_desk", f"SRE report from {report.reported_by}")
            st = await self._triaged(outcome.incident_id)
            if st is None:
                raise RuntimeError(f"incident {outcome.incident_id} vanished")
            result = IncidentReportOutcome(
                incident_id=outcome.incident_id,
                merged=outcome.merged,
                severity=st.severity.label if st.severity else None,
                status=st.status,
                started=sorted(st.agents),
            )
            log.info(
                "SRE report handled",
                extra={"merged": result.merged, "severity": result.severity, "started": result.started},
            )
            return result

    async def open_bridge(self, req: BridgeRequest) -> BridgeResult:
        incidents = await open_incidents(self.store, req.channel)
        if not incidents:
            log.info("bridge refused: no open incident", extra={"channel": req.channel})
            return BridgeResult(status="no_incident", detail=f"no open incident on {req.channel}: raise a ticket first")
        st = incidents[0]
        with bind_context(incident_id=st.incident_id):
            if st.bridge is not None and st.bridge.status != "failed":
                log.info("bridge exists", extra={"status": st.bridge.status})
                return BridgeResult(
                    status="exists", incident_id=st.incident_id, meet_url=st.bridge.meet_url, detail=st.bridge.status
                )
            task = self.controller.start_bridge(st.incident_id, requested_by=req.requested_by)
            if task is None:
                return BridgeResult(status="failed", incident_id=st.incident_id, detail="bridges are not available")
            await self.store.add_timeline(st.incident_id, "operator_desk", f"bridge requested by {req.requested_by}")
            log.info("bridge requested from the console")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), self.bridge_wait_s)  # still running: it carries on
            result = await self._bridge_result(st.incident_id)
            log.info("bridge request answered", extra={"status": result.status})
            return result

    async def _bridge_result(self, incident_id: str) -> BridgeResult:
        """What the meeting manager achieved, from the incident state (its `bridge` section and its agent run)."""
        st = await self.store.get(incident_id)
        bridge = st.bridge if st else None
        run = st.agents.get("meeting_manager") if st else None
        if bridge is not None and bridge.status == "ready":
            return BridgeResult(status="ready", incident_id=incident_id, meet_url=bridge.meet_url, detail="MIVA joins")
        if bridge is not None and bridge.status == "awaiting_approval":
            return BridgeResult(status="creating", incident_id=incident_id, detail="the bridge waits for approval")
        if (bridge is not None and bridge.status == "failed") or (run and run.status in ("failed", "timed_out")):
            reason = (bridge.error if bridge and bridge.error else None) or (run.error if run else None) or "failed"
            return BridgeResult(status="failed", incident_id=incident_id, detail=f"bridge not created: {reason}"[:300])
        return BridgeResult(status="creating", incident_id=incident_id, detail="creating the bridge; MIVA will join")
