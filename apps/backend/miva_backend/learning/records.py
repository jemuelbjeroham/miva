"""Closed IncidentState -> PastIncident: what the knowledge base keeps (built by code, no model)."""

from __future__ import annotations

from miva_contracts.incident import IncidentState, PastIncident


def to_past_incident(st: IncidentState) -> PastIncident:
    if st.closure is None:
        raise ValueError(f"{st.incident_id} is not closed")
    det, sev, ms, ts = st.detection, st.severity, st.meeting_summary, st.troubleshooting
    approved = ms.approved if ms and ms.status == "approved" else None
    plan = ts.plan if ts else None
    return PastIncident(
        incident_id=st.incident_id,
        opened_at=st.opened_at,
        closed_at=st.closure.closed_at,
        duration_s=max(0.0, (st.closure.closed_at - st.opened_at).total_seconds()),
        channel=st.channel,
        rule_id=det.rule_id if det else None,
        related_rules=list(det.related_rules) if det else [],
        fault_domain=det.fault_domain if det else None,
        severity=sev.label if sev else None,
        owning_team=det.owning_team if det else None,
        issue=st.summary,
        summary=approved,
        resolution_note=st.closure.resolution_note,
        plan_summary=plan.summary if plan else None,
        citations=list(plan.citations) if plan else [],
        reviewed_by=(ms.reviewed_by if approved and ms else None) or st.closure.closed_by,
    )
