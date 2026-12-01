"""Troubleshooting agent: gathers evidence (code) and writes the initial troubleshooting plan (Gemini).

- Evidence: recent channel logs, approved runbooks, similar past incidents (`agents/evidence.py`). All fenced.
  Past incidents come from incident knowledge: closed incidents with their reviewed summary (the learning loop).
- Output: a typed `TroubleshootingPlan`, checked by code: tools must exist in policies/actions.yaml (unknown
  names are dropped), citations must be ids that were provided.
- No model: a low-confidence plan from the best-matching runbook's numbered steps.
- Advisory only: it never calls a tool that changes anything. Writes only the `troubleshooting` section.
- Re-plan: when the executor hands back (a step failed or did not show what was expected), `replan(incident_id)`
  writes a new revision of the plan from fresh evidence plus what the executor already ran. No model: no re-plan.
Runs standalone: `await TroubleshootingAgent(...).run(incident_id)`; `advise(text, channel)` answers someone who
asks to troubleshoot an issue (chat / voice) without opening an incident.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

from miva_contracts import IncidentStatus
from miva_contracts.incident import (
    ExecutionSection,
    Hypothesis,
    IncidentState,
    PastIncident,
    TroubleshootAdvice,
    TroubleshootingPlan,
    TroubleshootingSection,
    TroubleshootStep,
)
from miva_contracts.untrusted import fence_untrusted
from miva_observability import get_logger

from ..state.store import StateStore
from .evidence import Evidence, EvidenceGatherer
from .llm import StructuredLLM, load_prompt
from .meeting_manager import incident_facts

log = get_logger(__name__)
NAME = "troubleshooting_agent"


def _log_line(e) -> str:
    side = f" {e.side.value}" if e.side else ""
    attrs = " ".join(f"{k}={v}" for k, v in list(e.attrs.items())[:8])
    return f"{e.ts:%H:%M:%S} {e.system}{side} {e.level} {e.message[:200]} {attrs}"


def past_incident_text(p: PastIncident) -> str:
    """A closed incident as the model sees it: the issue, then what the reviewed summary says really happened."""
    s = p.summary
    lines = [
        f"[{p.incident_id}] {p.severity.value if p.severity else ''} {p.channel or ''} rule={p.rule_id}: {p.issue}"
    ]
    if s:
        lines += [f"  summary: {s.headline}", f"  what happened: {s.what_happened}"]
        lines += [f"  root cause: {s.root_cause}"] if s.root_cause else []
        lines += [f"  resolution: {s.resolution}"] if s.resolution else []
        lines += [f"  what worked: {'; '.join(s.what_worked)}"] if s.what_worked else []
    if p.resolution_note:
        lines.append(f"  closing note: {p.resolution_note}")
    if p.plan_summary:
        lines.append(f"  initial plan was: {p.plan_summary}")
    return "\n".join(lines)


def build_prompt(st: IncidentState, ev: Evidence, tools: set[str]) -> str:
    past = "\n\n".join(past_incident_text(p) for p in ev.past)
    parts = [
        "Incident facts:\n" + fence_untrusted(json.dumps(incident_facts(st), default=str), "incident", 3000),
        "Recent channel logs:\n" + fence_untrusted("\n".join(_log_line(e) for e in ev.logs) or "(none)", "logs", 9000),
        "Approved runbooks:\n"
        + fence_untrusted("\n\n".join(f"[{d.id}] {d.title}\n{d.body}" for d in ev.runbooks) or "(none)", "runbooks"),
        "Similar past incidents (closed, reviewed by a person):\n"
        + fence_untrusted(past or "(none)", "past_incidents", 8000),
        "Allowed tools (exact names): " + ", ".join(sorted(tools)),
    ]
    return "\n\n".join(parts)


def execution_text(ex: ExecutionSection) -> str:
    """What the executor already did, as the model sees it on a re-plan (outputs are tool text: UNTRUSTED)."""
    lines = []
    for r in ex.steps:
        line = f"{r.n}. [{r.status}] {r.action}" + (f" (tool {r.tool})" if r.tool else "")
        if r.observation:
            line += f"\n   observed: {r.observation}"
        if r.error:
            line += f"\n   error: {r.error}"
        if r.output and r.status in ("done", "unexpected", "failed"):
            line += f"\n   output: {r.output[:400]}"
        lines.append(line)
    return "\n".join(lines)


def check_plan(plan: TroubleshootingPlan, ev: Evidence, tools: set[str]) -> TroubleshootingPlan:
    """Deterministic post-checks: no invented tools, no invented citations, steps renumbered."""
    known_ids = {d.id for d in ev.runbooks} | {p.incident_id for p in ev.past}
    bad_tools = [s.tool for s in plan.steps if s.tool and s.tool not in tools]
    bad_cites = [c for c in plan.citations if c not in known_ids]
    if bad_tools or bad_cites:
        log.warning("plan corrected", extra={"unknown_tools": bad_tools, "unknown_citations": bad_cites})
    steps = [
        s.model_copy(update={"n": i, "tool": s.tool if s.tool in tools else None}) for i, s in enumerate(plan.steps, 1)
    ]
    return plan.model_copy(update={"steps": steps, "citations": [c for c in plan.citations if c in known_ids]})


def runbook_plan(st: IncidentState, ev: Evidence, tools: set[str]) -> TroubleshootingPlan | None:
    if not ev.runbooks:
        return None
    rb = ev.runbooks[0]
    steps = []
    for i, line in enumerate(rb.steps()[:12], 1):
        tool = next((t for t in tools if f"({t}" in line), None)
        steps.append(TroubleshootStep(n=i, action=line[:300], tool=tool, why=f"From runbook {rb.id}"))
    if not steps:
        return None
    return TroubleshootingPlan(
        summary=f"No model available: steps from runbook {rb.id} ({rb.title}).",
        hypotheses=[Hypothesis(cause=rb.title[:300], likelihood="medium", evidence=[st.summary[:300]])],
        steps=steps,
        citations=[rb.id],
        confidence="low",
    )


class TroubleshootingAgent:
    name = NAME

    def __init__(
        self, store: StateStore, gatherer: EvidenceGatherer, tools: set[str], *, llm: StructuredLLM | None = None
    ) -> None:
        self.store, self.gatherer, self.tools, self.llm = store, gatherer, tools, llm

    async def _put(self, incident_id: str, section: TroubleshootingSection) -> None:
        await self.store.put_section(incident_id, "troubleshooting", section, writer=NAME)

    async def run(self, incident_id: str) -> TroubleshootingSection:
        st = await self.store.get(incident_id)
        if st is None:
            raise ValueError(f"unknown incident {incident_id}")
        await self._put(incident_id, TroubleshootingSection(status="gathering"))
        log.info("troubleshooting started", extra={"model": self.llm is not None})
        ev = await self.gatherer.gather(st)
        plan: TroubleshootingPlan | None = None
        error: str | None = None
        if self.llm is not None:
            try:
                plan = await self.llm.generate(TroubleshootingPlan, load_prompt(NAME), build_prompt(st, ev, self.tools))
                plan = check_plan(plan, ev, self.tools)
            except Exception as e:  # noqa: BLE001 - fall back to the runbook below
                log.warning("troubleshooting model failed", extra={"incident_id": incident_id}, exc_info=True)
                error = f"model failed: {type(e).__name__}"
        source = "model" if plan is not None else "runbook"
        if plan is None:
            plan = runbook_plan(st, ev, self.tools)
        if plan is None:
            section = TroubleshootingSection(
                status="failed", evidence=ev.counts(), error=error or "no model and no matching runbook"
            )
            await self._put(incident_id, section)
            log.warning("no troubleshooting plan", extra={"error": section.error})
            await self.store.add_timeline(incident_id, NAME, f"no plan: {section.error}")
            return section
        log.info(
            "plan posted",
            extra={
                "source": source,
                "steps": len(plan.steps),
                "confidence": plan.confidence,
                "citations": plan.citations,
            },
        )
        section = TroubleshootingSection(status="ready", plan=plan, evidence=ev.counts(), error=error)
        await self._put(incident_id, section)
        await self.store.add_timeline(
            incident_id, NAME, f"initial plan posted: {len(plan.steps)} steps, confidence {plan.confidence}"
        )
        return section

    async def replan(self, incident_id: str) -> TroubleshootingSection:
        """The executor handed back: write the next revision of the plan (fresh evidence + what already ran)."""
        st = await self.store.get(incident_id)
        if st is None:
            raise ValueError(f"unknown incident {incident_id}")
        prev, ex = st.troubleshooting, st.execution
        if prev is None or prev.plan is None or ex is None:
            return TroubleshootingSection(status="failed", error="nothing to re-plan")
        reason = ex.reason or f"execution {ex.status}"
        if self.llm is None:
            await self.store.add_timeline(incident_id, NAME, "no re-plan: no model available")
            log.warning("re-plan skipped: no model")
            return TroubleshootingSection(status="failed", error="no model to re-plan")
        ev = await self.gatherer.gather(st)
        user = "\n\n".join(
            [
                build_prompt(st, ev, self.tools),
                "Previous plan:\n" + fence_untrusted(prev.plan.summary, "previous_plan", 800),
                "What the executor already ran (in order):\n"
                + fence_untrusted(execution_text(ex), "executed_steps", 6000),
                f"Why it handed back: {reason}",
                "Write the next plan: do not repeat checks that already answered; start from what they showed.",
            ]
        )
        try:
            plan = check_plan(await self.llm.generate(TroubleshootingPlan, load_prompt(NAME), user), ev, self.tools)
        except Exception as e:  # noqa: BLE001 - keep the previous plan; a person takes over
            log.warning("re-plan failed", exc_info=True)
            await self.store.add_timeline(incident_id, NAME, f"re-plan failed: {type(e).__name__}")
            return TroubleshootingSection(status="failed", error=f"model failed: {type(e).__name__}")
        section = TroubleshootingSection(
            status="ready", plan=plan, evidence=ev.counts(), revision=prev.revision + 1, replan_reason=reason[:600]
        )
        await self._put(incident_id, section)
        await self.store.add_timeline(
            incident_id, NAME, f"plan revision {section.revision} posted: {len(plan.steps)} steps ({reason[:120]})"
        )
        log.info("re-plan posted", extra={"revision": section.revision, "steps": len(plan.steps)})
        return section

    async def advise(self, text: str, channel: str | None = None) -> TroubleshootAdvice:
        """Someone asked to troubleshoot an issue: same evidence and checks, nothing written to any incident."""
        log.info("troubleshooting advice asked", extra={"chars": len(text), "channel": channel})
        t = datetime.now(UTC)
        st = IncidentState(
            incident_id=f"ASK-{uuid4().hex[:8]}",
            version=1,
            opened_at=t,
            updated_at=t,
            status=IncidentStatus.DETECTED,
            channel=channel,
            summary=text[:500],
        )
        ev = await self.gatherer.gather(st)
        plan, source = None, "model"
        if self.llm is not None:
            try:
                plan = check_plan(
                    await self.llm.generate(TroubleshootingPlan, load_prompt(NAME), build_prompt(st, ev, self.tools)),
                    ev,
                    self.tools,
                )
            except Exception:  # noqa: BLE001 - runbook fallback below
                log.warning("troubleshooting model failed (advice)", exc_info=True)
        if plan is None:
            plan, source = runbook_plan(st, ev, self.tools), "runbook"
        log.info("advice given", extra={"source": source if plan else "none", **ev.counts()})
        return TroubleshootAdvice(
            plan=plan,
            source=source if plan else "none",
            evidence=ev.counts(),
            past_incidents=[p.incident_id for p in ev.past],
        )
