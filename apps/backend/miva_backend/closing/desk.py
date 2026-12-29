"""The close desk: MIVA asks the SRE whether a fixed incident can be closed. Code only, no model.

open(st)       the watcher saw the incident's scope healthy for `healthy_hold_s` (mitigated): MIVA writes what was done
               to the ticket and asks on the SRE console (a close review: the incident's details, editable, with
               Close and Monitor). The details are the meeting summary's draft when there was a bridge, else a draft
               built here from the incident (detection, T1, the executor's steps).
withdraw(st)   the fault came back (relapse): the question is withdrawn; the next mitigation asks again.
decide(...)    the SRE's answer, from the session:
                 close   -> the details become the reviewed summary (the meeting summary approved with the SRE's edits,
                            or recorded as reviewed when there was no bridge), the incident is closed, its ticket is
                            closed, and the learning loop takes it in.
                 monitor -> it stays open (mitigated) and watched; the edits are kept; the ticket says so. It is
                            closed later from the console (the same card) or by asking MIVA (`close_by_miva`).
               While MIVA is still on the incident's bridge and no meeting summary exists yet, Close waits (the
               summary is written when she leaves, and is reviewed in this card); Monitor does not.
close_by_miva  MCP `close_incident` from the SRE console agent, after the person approved it on the console: closes
               with the details as they stand.
request        MCP `request_close` from MIVA on the bridge (someone there asked to close it): opens the same close
               review card on the SRE console (or says it is already there). Nothing is closed: the SRE decides.

Who decided always comes from the transport (session / console seat), never from a body or a model.
"""

from __future__ import annotations

from datetime import UTC, datetime

from miva_contracts import IncidentStatus
from miva_contracts.console import (
    CloseDecision,
    CloseOutcome,
    CloseReviewItem,
    CloseReviewRequest,
    CloseReviewRequestOutcome,
    MivaCloseRequest,
)
from miva_contracts.incident import CloseReviewSection, IncidentState, IncidentSummary
from miva_observability import bind_context, get_logger

from ..activity.feed import Activity, NullActivity
from ..console.rosters import RosterStore, fresh
from ..orchestrator.controller import CloseRefused, IncidentController
from ..state.store import StateStore, UnknownIncident
from ..tickets.gateway import TicketGateway

log = get_logger(__name__)
NAME = "close_desk"
ACTIVE = ("pending", "monitoring")


def _clip(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def fix_lines(st: IncidentState) -> list[str]:
    """What was done on the incident, one line per executor step that ran (with who approved an action)."""
    ex = st.execution
    out = []
    for r in ex.steps if ex else []:
        if r.status in ("pending", "skipped"):
            continue
        who = f", approved by {r.decided_by}" if r.decided_by and r.status not in ("rejected", "expired") else ""
        tool = f" ({r.tool})" if r.tool else ""
        out.append(_clip(f"step {r.n}: {r.action}{tool}: {r.status}{who}", 300))
    for a in st.actions.items if st.actions else []:  # asked of MIVA on the console / bridge, outside the plan
        out.append(_clip(a.line(), 300))
    return out[:12]


def build_draft(st: IncidentState, now: datetime) -> IncidentSummary:
    """The incident's details for the SRE to edit, built from what MIVA recorded (UNTRUSTED log text included)."""
    det, sit, sev, ex = st.detection, st.situation, st.severity, st.execution
    where = st.channel or st.incident_id
    label = sev.label.value if sev else "unrated"
    happened = [f"{st.opened_at:%H:%M} UTC: {st.summary}" + (f" (rule {det.rule_id}, {label})" if det else "")]
    if sit and sit.status == "localised" and sit.suspected_component:
        happened.append(f"MIVA localised it to {sit.suspected_component} ({sit.confidence:.0%} confident).")
    actions = [r for r in (ex.steps if ex else []) if r.status == "done" and r.tier not in (None, "read_only")]
    reads = [r for r in (ex.steps if ex else []) if r.status == "done" and r.tier == "read_only"]
    if reads:
        happened.append(f"MIVA ran {len(reads)} check{'s' if len(reads) != 1 else ''}.")
    for r in actions:
        happened.append(f"{r.action}" + (f" (approved by {r.decided_by})." if r.decided_by else "."))
    asked = [a for a in (st.actions.items if st.actions else []) if a.ok]
    for a in asked:
        happened.append(f"{a.line()}.")
    mitigated = st.watch.mitigated_at if st.watch and st.watch.mitigated_at else now
    happened.append(f"{mitigated:%H:%M} UTC: {where} healthy again.")
    minutes = max(1, round((mitigated - st.opened_at).total_seconds() / 60))
    redundancy = {
        "backup_healthy": "the backup path stayed healthy",
        "backup_degraded": "the backup path was degraded",
        "no_backup": "there was no backup path",
    }.get(sit.redundancy if sit else "unknown", "")
    impact = f"{label} on {where} for about {minutes} min" + (f"; {redundancy}." if redundancy else ".")
    root = None
    if sit and sit.status == "localised" and sit.confident and sit.suspected_component:
        root = f"{sit.suspected_component} failed" + (f" ({', '.join(sit.symptoms[:4])})" if sit.symptoms else "")
    done = [r.action for r in actions] + [a.line() for a in asked]
    if done:
        resolution = "; ".join(done)
    else:
        resolution = "The channel recovered; no action was run through MIVA."
    return IncidentSummary(
        headline=_clip(f"{where}: {st.summary}", 160),
        what_happened=_clip(" ".join(happened), 1500),
        impact=_clip(impact, 500),
        root_cause=_clip(root, 600) if root else None,
        resolution=_clip(resolution, 600),
        what_worked=[_clip(x, 300) for x in done][:8],
        follow_ups=[],
    )


class CloseDesk:
    def __init__(
        self,
        store: StateStore,
        controller: IncidentController,
        *,
        tickets: TicketGateway | None = None,
        activity: Activity | None = None,
        rosters: RosterStore | None = None,
        roster_stale_s: float = 120.0,
        clock=lambda: datetime.now(UTC),
    ) -> None:
        self.store, self.controller, self.tickets = store, controller, tickets
        self.activity, self.clock = activity or NullActivity(), clock
        self.rosters, self.roster_stale_s = rosters, roster_stale_s

    async def _on_bridge(self) -> set[str]:
        """Incidents MIVA is in the call for now (the voice agent's roster heartbeat is fresh)."""
        if self.rosters is None:
            return set()
        now = self.clock()
        return {iid for iid, r in (await self.rosters.all()).items() if fresh(r, now, self.roster_stale_s)}

    async def _put(self, incident_id: str, section: CloseReviewSection) -> None:
        await self.store.put_section(incident_id, "close_review", section, writer=NAME)

    async def _comment(self, st: IncidentState, text: str) -> bool:
        if self.tickets is None or st.ticket is None:
            return False
        try:
            await self.tickets.comment(st.incident_id, st.ticket.ticket_id, text)
        except Exception as e:  # noqa: BLE001 - the question still goes to the console
            log.warning("ticket comment failed", extra={"error": type(e).__name__})
            return False
        return True

    # ------------------------------------------------------------------ the watcher
    async def open(self, st: IncidentState, held_s: float) -> CloseReviewSection:
        """The fix held: write it to the ticket and ask the SRE on the console."""
        with bind_context(incident_id=st.incident_id):
            now = self.clock()
            prev = st.close_review
            fix = fix_lines(st)
            done = "\n".join(f"- {f}" for f in fix) or "- no step was run through MIVA"
            text = (
                f"MIVA: {st.channel or st.incident_id} has been healthy for {round(held_s)} s; incident mitigated.\n"
                f"What was done:\n{done}\nAsked the SRE to close it or keep it under monitoring."
            )
            commented = await self._comment(st, text)
            section = CloseReviewSection(
                status="pending", draft=build_draft(st, now), fix=fix, opened_at=now, ticket_updated=commented,
                reviews=(prev.reviews + 1) if prev else 1,
            )  # fmt: skip
            await self._put(st.incident_id, section)
            await self.store.add_timeline(st.incident_id, NAME, "fix held: SRE asked to close or keep monitoring")
            await self.activity.note(
                st.incident_id, "miva_system", "asked the SRE to close the incident", outcome="info",
                detail="close review on the SRE console",
            )  # fmt: skip
            log.info("close review opened", extra={"ticket_updated": commented, "steps": len(fix)})
            return section

    async def request(self, incident_id: str, req: CloseReviewRequest) -> CloseReviewRequestOutcome:
        """Someone on the bridge asked MIVA to close the incident: put the close review on the SRE console."""
        with bind_context(incident_id=incident_id):
            st = await self.store.get(incident_id)
            if st is None:
                return CloseReviewRequestOutcome(incident_id=incident_id, outcome="unknown", detail="no such incident")
            if st.status == IncidentStatus.CLOSED:
                return CloseReviewRequestOutcome(incident_id=incident_id, outcome="closed", detail="already closed")
            bridge = incident_id in await self._on_bridge() and st.meeting_summary is None
            wait = (" Close unlocks when the call ends and MIVA has written the meeting summary; Monitor works now."
                    if bridge else "")  # fmt: skip
            cr = st.close_review
            if cr is not None and cr.status in ACTIVE:
                return CloseReviewRequestOutcome(
                    incident_id=incident_id, outcome="already_open", on_bridge=bridge,
                    detail=f"the close review is already on the SRE console ({cr.status}).{wait}",
                )  # fmt: skip
            now = self.clock()
            section = CloseReviewSection(
                status="pending", draft=build_draft(st, now), fix=fix_lines(st), opened_at=now,
                reviews=(cr.reviews + 1) if cr else 1,
            )  # fmt: skip
            await self._put(incident_id, section)
            await self.store.add_timeline(incident_id, NAME, f"close asked on the bridge ({req.requested_by})")
            await self.activity.note(
                incident_id, "miva_system", "asked on the bridge to close: close review on the SRE console",
                outcome="info", detail="the SRE chooses Close or Monitor",
            )  # fmt: skip
            log.info("close review requested", extra={"by": req.requested_by, "on_bridge": bridge})
            return CloseReviewRequestOutcome(
                incident_id=incident_id, outcome="opened", on_bridge=bridge,
                detail=f"the close review is on the SRE console: the SRE chooses Close or Monitor there.{wait}",
            )  # fmt: skip

    async def withdraw(self, st: IncidentState) -> None:
        cr = st.close_review
        if cr is None or cr.status not in ACTIVE:
            return
        await self._put(st.incident_id, cr.model_copy(update={"status": "withdrawn"}))
        await self.store.add_timeline(st.incident_id, NAME, "close review withdrawn: the fault came back")
        log.info("close review withdrawn", extra={"incident_id": st.incident_id})

    # ------------------------------------------------------------------ the console
    @staticmethod
    def details(st: IncidentState) -> tuple[str, IncidentSummary] | None:
        """What the SRE edits: their own saved edits, else the meeting summary, else the incident's draft."""
        cr, ms = st.close_review, st.meeting_summary
        if cr is None:
            return None
        if cr.decided_by:  # Monitor kept the SRE's edits
            return (
                "meeting" if ms is not None and ms.status in ("pending_review", "approved") else "incident"
            ), cr.draft
        if ms is not None and ms.status == "approved" and ms.approved is not None and ms.source != "review":
            return "meeting", ms.approved
        if ms is not None and ms.status == "pending_review" and ms.draft is not None:
            return "meeting", ms.draft
        return "incident", cr.draft

    async def items(self, limit: int = 200) -> list[CloseReviewItem]:
        out, live = [], await self._on_bridge()
        for st in await self.store.list_recent(limit):
            cr = st.close_review
            if cr is None or cr.status not in ACTIVE or st.status == IncidentStatus.CLOSED:
                continue
            source, details = self.details(st)  # type: ignore[misc]
            out.append(CloseReviewItem(
                incident_id=st.incident_id, status=cr.status, severity=st.severity.label if st.severity else None,  # type: ignore[arg-type]
                channel=st.channel, issue=st.summary, ticket_id=st.ticket.ticket_id if st.ticket else None,
                source=source, details=details, fix=cr.fix, opened_at=cr.opened_at,  # type: ignore[arg-type]
                mitigated_at=st.watch.mitigated_at if st.watch else None,
                decided_by=cr.decided_by if cr.status == "monitoring" else None,
                on_bridge=st.incident_id in live and st.meeting_summary is None,
            ))  # fmt: skip
        return out

    async def active(self) -> set[str]:
        """Incidents with a close review open: their meeting summary is reviewed in it, not on its own card."""
        return {i.incident_id for i in await self.items()}

    async def _get(self, incident_id: str) -> IncidentState:
        st = await self.store.get(incident_id)
        if st is None:
            raise UnknownIncident(incident_id)
        if st.status == IncidentStatus.CLOSED:
            raise CloseRefused("the incident is already closed")
        return st

    async def decide(self, incident_id: str, body: CloseDecision, who: str) -> CloseOutcome:
        with bind_context(incident_id=incident_id):
            st = await self._get(incident_id)
            cr = st.close_review
            if cr is None or cr.status not in ACTIVE:
                raise CloseRefused("MIVA has not asked to close this incident (or the fault came back)")
            if body.action == "monitor":
                return await self._monitor(st, cr, body.details, who)
            return await self._close(st, body.details, who, body.details.resolution)

    async def close_by_miva(self, incident_id: str, req: MivaCloseRequest) -> CloseOutcome:
        """The SRE asked MIVA to close it (and approved that on the console): close with the details as they stand."""
        with bind_context(incident_id=incident_id):
            st = await self._get(incident_id)
            got = self.details(st)
            details = got[1] if got else build_draft(st, self.clock())
            note = (req.note or "").strip() or details.resolution
            return await self._close(st, details, f"{req.requested_by} via MIVA", note)

    async def _monitor(self, st: IncidentState, cr: CloseReviewSection, details: IncidentSummary,
                       who: str) -> CloseOutcome:  # fmt: skip
        now = self.clock()
        await self._put(st.incident_id, cr.model_copy(
            update={"status": "monitoring", "draft": details, "decided_by": who, "decided_at": now}
        ))  # fmt: skip
        await self.store.add_timeline(st.incident_id, NAME, f"kept under monitoring by {who}")
        await self._comment(st, f"MIVA: {who} is keeping {st.incident_id} under monitoring; it stays open and watched.")
        await self.activity.note(st.incident_id, "miva_system", f"kept under monitoring by {who}", outcome="info")
        log.info("incident kept under monitoring", extra={"by": who})
        return CloseOutcome(incident_id=st.incident_id, action="monitor", status=st.status.value,
                            ticket_id=st.ticket.ticket_id if st.ticket else None,
                            detail="kept open and watched; close it from the console or ask MIVA")  # fmt: skip

    async def _close(self, st: IncidentState, details: IncidentSummary, who: str, note: str | None) -> CloseOutcome:
        iid, ms = st.incident_id, st.meeting_summary
        if ms is None and iid in await self._on_bridge():
            raise CloseRefused("MIVA is still on the bridge: end the call (or ask her to leave) and she writes the "
                               "meeting summary for you to review here")  # fmt: skip
        if ms is not None and ms.status == "drafting":
            raise CloseRefused("MIVA is still writing the meeting summary: try again in a minute")
        if ms is not None and ms.status == "pending_review":
            await self.controller.approve_summary(iid, details, who)
        elif ms is None or ms.status == "failed":
            await self.controller.record_reviewed_details(iid, details, who)
        cr = st.close_review
        if cr is not None:
            await self._put(iid, cr.model_copy(
                update={"status": "closed", "draft": details, "decided_by": who, "decided_at": self.clock()}
            ))  # fmt: skip
        final = await self.controller.close(iid, who, (note or "").strip()[:1000] or None)
        closure = final.closure
        ticket_closed = bool(closure and closure.ticket_closed)
        await self.activity.note(iid, "miva_system", f"incident closed by {who}", outcome="ok",
                                 detail="ticket closed" if ticket_closed else None)  # fmt: skip
        log.info("incident closed from the close review", extra={"by": who, "ticket_closed": ticket_closed})
        return CloseOutcome(
            incident_id=iid, action="close", status=final.status.value,
            ticket_id=final.ticket.ticket_id if final.ticket else None, ticket_closed=ticket_closed,
            learned=bool(closure and closure.learned),
            detail="closed" + (", ticket closed" if ticket_closed else "")
            + (", learned" if closure and closure.learned else ""),
        )  # fmt: skip
