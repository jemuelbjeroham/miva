"""Ticket desk: makes sure an incident is tracked in exactly one ticket, without duplicates (deterministic code).

raise_for(incident, report):
    the incident already has a ticket                          -> reuse it (the report is added as a comment)
    an open ticket on the channel is for this incident         -> reuse it (no model needed)
    an open ticket on the channel scores >= threshold          -> same issue: reuse it, comment, no new ticket
      (a ticket about the other side, A vs B, is never the same issue: code skips it before scoring)
    otherwise                                                  -> new ticket; every other open ticket on the channel
                                                                  is listed as related in it
Priority comes from the incident's severity (PRIORITY_OF_SEVERITY), never from a model. Writes only the incident's
`ticket` section. Report text is what an operator said: UNTRUSTED, carried as data into the ticket.
"""

from __future__ import annotations

from miva_contracts.incident import IncidentState, TicketSection
from miva_contracts.operator import OperatorReport
from miva_contracts.tickets import PRIORITY_OF_SEVERITY, Ticket, TicketDraft
from miva_observability import get_logger

from ..state.store import StateStore
from .gateway import TicketGateway
from .matcher import IssueMatcher, side_conflict, threshold_of

log = get_logger(__name__)
NAME = "ticket_desk"


def issue_text(st: IncidentState, report: OperatorReport | None) -> str:
    """One sentence about the issue, the way a ticket title reads (what the matcher compares)."""
    if report is None:
        return st.summary[:200]
    side = f" side {report.side.value}" if report.side else ""
    return f"{report.channel}{side}: {report.symptom}"[:200]


def describe(st: IncidentState, report: OperatorReport | None) -> str:
    sev = st.severity.label.value if st.severity else "not rated yet"
    lines = [f"MIVA incident {st.incident_id} ({sev}). Detected: {st.summary[:300]}"]
    if report is not None:
        lines += [
            "",
            f"Reported by {report.reported_by}" + (f" at {report.desk}" if report.desk else "") + " (operator console)",
            f"Channel: {report.channel}" + (f", side {report.side.value}" if report.side else ""),
            f"What they see / hear: {report.symptom}",
            f"Since: {report.started}",
            f"On air: {'yes' if report.on_air else 'no'}",
            f"Viewer impact: {report.viewer_impact}",
        ]
        if report.programme:
            lines.append(f"Programme: {report.programme}")
        if report.tried:
            lines.append(f"Already tried: {report.tried}")
        if report.alarms:
            alarms = ", ".join(f"{a.kind} ({a.severity}) on {a.source_id}" for a in report.alarms[:10])
            lines.append(f"Console alarms: {alarms}")
    return "\n".join(lines)[:3800]


class TicketDesk:
    name = NAME

    def __init__(self, store: StateStore, gateway: TicketGateway, matcher: IssueMatcher) -> None:
        self.store, self.gateway, self.matcher = store, gateway, matcher

    async def raise_for(
        self, incident_id: str, report: OperatorReport | None = None, *, force_new: bool = False
    ) -> TicketSection:
        """`force_new`: a person said this is not a duplicate: raise a new ticket even if an open one looks alike."""
        st = await self.store.get(incident_id)
        if st is None:
            raise ValueError(f"unknown incident {incident_id}")
        if st.ticket is not None:
            log.info("incident already has a ticket", extra={"ticket_id": st.ticket.ticket_id})
            if report is not None:
                await self._note(incident_id, st.ticket.ticket_id, st, report)
            return st.ticket.model_copy(update={"reused": True})  # for this report: no new ticket

        issue = issue_text(st, report)
        candidates = await self.gateway.open_on_channel(incident_id, st.channel) if st.channel else []
        match, score = (None, 0.0) if force_new else await self._best_match(incident_id, issue, candidates)
        if match is not None:
            await self._note(incident_id, match.id, st, report)
            section = TicketSection(
                ticket_id=match.id,
                system=match.system,
                url=match.url,
                reused=True,
                match_score=score,
                reported_by=report.reported_by if report else None,
            )
            event = f"same issue as open ticket {match.id} (score {score:.2f}): no new ticket"
        else:
            related = [t.id for t in candidates]
            sev = st.severity.label if st.severity else None
            draft = TicketDraft(
                title=issue,
                description=describe(st, report),
                channel=st.channel,
                priority=PRIORITY_OF_SEVERITY[sev] if sev else "medium",
                severity=sev,
                incident_id=incident_id,
                related=related,
            )
            ticket = await self.gateway.create(draft)
            section = TicketSection(
                ticket_id=ticket.id,
                system=ticket.system,
                url=ticket.url,
                match_score=score,
                related=related,
                reported_by=report.reported_by if report else None,
            )
            event = f"ticket {ticket.id} raised ({draft.priority})" + (
                f", related to {', '.join(related)}" if related else ""
            )
        await self.store.put_section(incident_id, "ticket", section, writer=NAME)
        await self.store.add_timeline(incident_id, NAME, event)
        log.info(
            "ticket decided",
            extra={
                "ticket_id": section.ticket_id,
                "reused": section.reused,
                "score": score,
                "candidates": len(candidates),
                "related": len(section.related),
            },
        )
        return section

    async def _best_match(
        self, incident_id: str, issue: str, candidates: list[Ticket]
    ) -> tuple[Ticket | None, float | None]:
        if not candidates:
            return None, None
        same_incident = next((t for t in candidates if t.incident_id == incident_id), None)
        if same_incident is not None:  # the ticket was raised for this very incident: no model needed
            return same_incident, 1.0
        comparable = [t for t in candidates if not side_conflict(issue, t.match_text())]
        if len(comparable) < len(candidates):
            log.info("tickets about the other side skipped", extra={"skipped": len(candidates) - len(comparable)})
        if not comparable:
            return None, None
        candidates = comparable
        scores = await self.matcher.scores(issue, [t.match_text() for t in candidates])
        best = max(range(len(candidates)), key=lambda i: scores[i])
        threshold = threshold_of(self.matcher)
        log.info(
            "duplicate check",
            extra={
                "matcher": getattr(getattr(self.matcher, "active", self.matcher), "name", "?"),
                "best": candidates[best].id,
                "score": scores[best],
                "threshold": threshold,
                "candidates": len(candidates),
            },
        )
        return (candidates[best] if scores[best] >= threshold else None), scores[best]

    async def _note(self, incident_id: str, ticket_id: str, st: IncidentState, report: OperatorReport | None) -> None:
        if report is None:
            return
        try:
            await self.gateway.comment(incident_id, ticket_id, "New operator report:\n" + describe(st, report))
        except Exception:  # noqa: BLE001 - the ticket exists; a missing comment is logged, not fatal
            log.warning("could not add the report to the ticket", extra={"ticket_id": ticket_id})
