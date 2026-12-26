"""Closed IncidentState -> PastIncident (the local incident memory) and -> IncidentRecord (the knowledge ingestion
service). Built by code, no model."""

from __future__ import annotations

from miva_contracts.incident import IncidentState, PastIncident
from miva_contracts.knowledge import IncidentRecord, WorkNote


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


# What a detector rule says about the issue and the system (rules added later by the learning loop are tagged from
# the text by the ingestion service instead).
RULE_SYMPTOM = {
    "asset_duration_mismatch": ["truncated_asset"],
    "source_feed_loss": ["no_signal"],
    "audio_silence": ["silence"],
    "probe_disagreement": ["black"],
    "channel_unprotected": ["no_signal"],
    "channel_off_air": ["no_signal", "black", "silence"],
}
RULE_SYSTEM = {
    "asset_duration_mismatch": ["playout"],
    "source_feed_loss": ["source"],
    "audio_silence": ["source"],
    "probe_disagreement": ["probe"],
    "probe_offline": ["probe"],
    "channel_unprotected": ["playout"],
    "channel_off_air": ["playout"],
}


# Timeline actors whose entries are people's or MIVA's work on the incident (not bookkeeping like state relays).
NOTE_ACTORS = ("executor_agent", "troubleshooting_agent", "operator_desk", "controller", "summarizer")


def work_notes(st: IncidentState, limit: int = 40) -> list[WorkNote]:
    """The incident's work notes, oldest first, built by code: each step the executor ran (what, and what it
    showed), what the reviewed summary says worked, the closing note. Redacted by the ingestion service."""
    notes: list[WorkNote] = []
    ex = st.execution
    for r in ex.steps if ex else []:
        if r.status in ("pending", "skipped"):
            continue
        what = f"step {r.n} [{r.status}] {r.action}" + (f" (tool {r.tool})" if r.tool else "")
        seen = r.observation or r.error or (r.output or "")[:200]
        notes.append(WorkNote(at=r.finished_at or r.started_at, author="executor_agent",
                              text=(f"{what}: {seen}" if seen else what)[:4000]))  # fmt: skip
    ms = st.meeting_summary
    approved = ms.approved if ms and ms.status == "approved" else None
    for w in approved.what_worked if approved else []:
        notes.append(WorkNote(author="bridge", text=f"worked: {w}"[:4000]))
    if st.closure and st.closure.resolution_note:
        notes.append(WorkNote(at=st.closure.closed_at, author="closed_by", text=st.closure.resolution_note[:4000]))
    if not notes:  # no executor run and no summary: MIVA's own timeline is the only record of the work
        notes = [WorkNote(at=e.ts, author=e.actor[:200], text=e.event[:4000])
                 for e in st.timeline if e.actor in NOTE_ACTORS]  # fmt: skip
    return notes[:limit]


def to_incident_record(st: IncidentState) -> IncidentRecord:
    """Closed IncidentState -> the knowledge ingestion service's IncidentRecord (built by code, no model).

    short_description / description (the embedded part) come from the approved summary when there is one, else from
    the detector's summary and the closing note; everything else is graph metadata.
    """
    if st.closure is None:
        raise ValueError(f"{st.incident_id} is not closed")
    det, sev, ms, ts, tk = st.detection, st.severity, st.meeting_summary, st.troubleshooting, st.ticket
    approved = ms.approved if ms and ms.status == "approved" else None
    note = st.closure.resolution_note
    if approved:
        short = approved.headline
        description = "\n\n".join(x for x in (approved.what_happened, approved.impact) if x)
    else:
        short = st.summary[:300] or st.incident_id
        description = "\n\n".join(x for x in (st.summary, note) if x)
    rule = det.rule_id if det else None
    side = det.signal.side.value if det and det.signal.side else None
    return IncidentRecord(
        incident_id=st.incident_id,
        short_description=short[:300] if len(short) >= 3 else f"{short} ({st.incident_id})",
        description=description[:20000],
        source="learning_loop",
        ticket_key=tk.ticket_id if tk else None,
        ticket_system=tk.system if tk and tk.system in ("simulated", "jira", "servicenow") else None,  # type: ignore[arg-type]
        status="closed",
        severity=sev.label.value if sev else None,  # type: ignore[arg-type]
        channel=st.channel,
        side=side,  # type: ignore[arg-type]
        fault_domain=det.fault_domain.value if det and det.fault_domain else None,  # type: ignore[arg-type]
        owning_team=det.owning_team.value if det and det.owning_team else None,
        rule_id=rule,
        symptoms=RULE_SYMPTOM.get(rule or "", []),
        systems=RULE_SYSTEM.get(rule or "", []),
        root_cause=approved.root_cause if approved else None,
        resolution=(approved.resolution if approved and approved.resolution else note),
        work_notes=work_notes(st),
        plan_summary=ts.plan.summary if ts and ts.plan else None,
        citations=list(ts.plan.citations)[:20] if ts and ts.plan else [],
        opened_at=st.opened_at,
        closed_at=st.closure.closed_at,
        reviewed_by=((ms.reviewed_by if approved and ms else None) or st.closure.closed_by)[:200],
    )
