"""Troubleshooting agent: gathers evidence (code) and writes the initial troubleshooting plan (Gemini).

- Evidence: recent channel logs, approved runbooks, similar past incidents (`agents/evidence.py`). All fenced.
- Output: a typed `TroubleshootingPlan`, checked by code: tools must exist in policies/actions.yaml (unknown
  names are dropped), citations must be ids that were provided.
- No model: a low-confidence plan from the best-matching runbook's numbered steps.
- Advisory only: it never calls a tool that changes anything. Writes only the `troubleshooting` section.
Runs standalone: `await TroubleshootingAgent(...).run(incident_id)`.
"""

from __future__ import annotations

import json

from miva_contracts.incident import (
    Hypothesis,
    IncidentState,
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


def build_prompt(st: IncidentState, ev: Evidence, tools: set[str]) -> str:
    past = "\n".join(
        f"[{p.incident_id}] {p.summary} | plan: "
        + (p.troubleshooting.plan.summary if p.troubleshooting and p.troubleshooting.plan else "n/a")
        for p in ev.past
    )
    parts = [
        "Incident facts:\n" + fence_untrusted(json.dumps(incident_facts(st), default=str), "incident", 3000),
        "Recent channel logs:\n" + fence_untrusted("\n".join(_log_line(e) for e in ev.logs) or "(none)", "logs", 9000),
        "Approved runbooks:\n"
        + fence_untrusted("\n\n".join(f"[{d.id}] {d.title}\n{d.body}" for d in ev.runbooks) or "(none)", "runbooks"),
        "Similar past incidents:\n" + fence_untrusted(past or "(none)", "past_incidents"),
        "Allowed tools (exact names): " + ", ".join(sorted(tools)),
    ]
    return "\n\n".join(parts)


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
