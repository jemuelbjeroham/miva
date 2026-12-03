"""The incident brief: the shared live picture, short enough for MIVA on the bridge to read on every wake
(GET /incidents/{id}/brief). Pure function of the incident state; text fields stay UNTRUSTED. When the
troubleshooting agent could not plan (not enough supporting documents) the brief carries its findings and what it
could not find, so every agent on the incident knows."""

from __future__ import annotations

from miva_contracts.incident import BriefStep, IncidentLiveBrief, IncidentState


def incident_brief(st: IncidentState, recent: int = 8) -> IncidentLiveBrief:
    ts, ex = st.troubleshooting, st.execution
    plan = ts.plan if ts else None
    runs = {r.n: r for r in ex.steps} if ex and ts and ex.plan_revision == ts.revision else {}
    steps = [
        BriefStep(n=s.n, action=s.action, tool=s.tool, status=runs[s.n].status if s.n in runs else "planned")
        for s in (plan.steps if plan else [])
    ]
    waiting = [f"step {r.n}: run {r.tool}" for r in runs.values() if r.status == "waiting_approval"]
    return IncidentLiveBrief(
        incident_id=st.incident_id,
        status=st.status,
        severity=st.severity.label if st.severity else None,
        channel=st.channel,
        summary=st.summary,
        owning_team=st.detection.owning_team if st.detection else None,
        plan_summary=plan.summary if plan else None,
        plan_revision=ts.revision if ts else 0,
        plan_confidence=plan.confidence if plan else None,
        troubleshooting=ts.status if ts else None,
        health=st.watch.health if st.watch else None,
        mitigated_at=st.watch.mitigated_at if st.watch else None,
        relapses=st.watch.relapses if st.watch else 0,
        findings=list(ts.findings.findings) if ts and ts.findings else [],
        not_found=list(ts.findings.not_found) if ts and ts.findings else [],
        execution=ex.status if ex else None,
        current_step=ex.current if ex else None,
        steps=steps,
        waiting_for_approval=waiting,
        bridge_url=st.bridge.meet_url if st.bridge else None,
        ticket_id=st.ticket.ticket_id if st.ticket else None,
        recent=[f"{e.ts:%H:%M:%S} {e.actor}: {e.event}" for e in st.timeline[-recent:]],
    )


def progress(st: IncidentState) -> str | None:
    """One line on what MIVA is doing on the incident (console voice / chat context)."""
    ts, ex = st.troubleshooting, st.execution
    w = st.watch
    if w is not None and st.status.value == "mitigated":
        return (
            f"mitigated (healthy since {w.healthy_since:%H:%M:%S}); a person closes it"
            if w.healthy_since
            else "mitigated"
        )
    if ts is None:
        return None
    if ts.status == "findings" and ts.findings is not None:
        return (
            f"no plan: not enough supporting documents; {len(ts.findings.findings)} findings, "
            f"{len(ts.findings.not_found)} not found"
        )
    if ts.status != "ready" or ts.plan is None:
        return f"troubleshooting: {ts.status}"
    rev = f" rev {ts.revision}" if ts.revision else ""
    head = f"plan{rev} ({len(ts.plan.steps)} steps)"
    if ex is None or ex.plan_revision != ts.revision:
        return f"{head} posted, not run"
    if ex.current is not None:
        cur = next((r for r in ex.steps if r.n == ex.current), None)
        state = cur.status.replace("_", " ") if cur else "running"
        return f"{head}: executor on step {ex.current}, {state}"
    counts = ", ".join(f"{n} {k}" for k, n in sorted(ex.counts().items()))
    return f"{head}: executor {ex.status.replace('_', ' ')} ({counts})"
