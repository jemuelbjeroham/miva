"""Scribe agent: after an SRE approves an incident's summary, it drafts what MIVA should learn beyond the summary.

    approved summary + incident facts + what the executor ran + timeline --Gemini--> ScribeDraft
        --code checks--> ScribeSection (drafts only):
            runbook          steps naming only known tools (policies/actions.yaml); anything else loses its tool
            alert rule       a request in words, handed to the detector rule editor: a RuleChangeProposal pending
                             approval, with the editor's own schema checks and dry run (never applied here)
            routing change   a proposed fault domain; the team is routing.yaml's (code), routing.yaml is changed by
                             a person
    no model: a template runbook from the summary's "what worked" and the executor's completed steps; no rule or
    routing drafts.
Nothing is published or applied: publishing a runbook (MCP `publish_runbook`) and applying a rule change need a
person's approval. Only reviewed material goes in (the approved summary). Writes only the `scribe` section.
Runs standalone: `await ScribeAgent(store, llm, policy, tools=...).run(incident_id)`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Literal, Protocol

from miva_contracts import FaultDomain
from miva_contracts.incident import (
    IncidentState,
    RoutingChangeDraft,
    RuleChangeProposal,
    RunbookDraft,
    RunbookStep,
    ScribeSection,
)
from miva_contracts.untrusted import fence_untrusted
from miva_observability import get_logger
from pydantic import BaseModel, Field

from ..orchestrator.policy import Policy
from ..state.store import StateStore
from .llm import StructuredLLM, load_prompt
from .meeting_manager import incident_facts, scrub

log = get_logger(__name__)
NAME = "scribe_agent"
DONE = ("done",)  # StepStatus: ran, and the result looked as expected


class RuleProposer(Protocol):
    async def propose(self, text: str, requested_by: str) -> RuleChangeProposal: ...


class NotReviewed(RuntimeError):
    """The incident has no approved summary: nothing reviewed to learn from."""


class ScribeStep(BaseModel):
    action: str = Field(max_length=300)
    tool: str | None = Field(default=None, max_length=64)
    check: str | None = Field(default=None, max_length=300)


class ScribeRouting(BaseModel):
    proposed_domain: Literal["source", "playout", "monitoring"]
    reason: str = Field(max_length=400)


class ScribeDraft(BaseModel):
    runbook_title: str = Field(max_length=120)
    symptoms: list[str] = Field(default_factory=list, max_length=6)
    steps: list[ScribeStep] = Field(default_factory=list, max_length=12)
    alert_rule_change: str | None = Field(default=None, max_length=600)  # in words, for the rule editor
    routing_change: ScribeRouting | None = None


def executed(st: IncidentState) -> list[dict]:
    ex = st.execution
    if ex is None:
        return []
    return [
        {"n": r.n, "action": r.action, "tool": r.tool, "status": r.status, "observation": r.observation}
        for r in ex.steps
    ]


def build_prompt(st: IncidentState) -> str:
    approved = st.meeting_summary.approved if st.meeting_summary else None
    assert approved is not None
    det = st.detection
    facts = {
        **incident_facts(st),
        "fault_domain": det.fault_domain.value if det and det.fault_domain else None,
        "routed_by": det.routing.source if det and det.routing else None,
    }
    timeline = "\n".join(f"{e.ts:%H:%M:%S} {e.actor}: {e.event}" for e in st.timeline[-40:])
    return "\n\n".join([
        "Incident facts:\n" + fence_untrusted(json.dumps(facts, default=str), "incident", 3000),
        "Approved incident summary (an SRE reviewed it):\n"
        + fence_untrusted(approved.model_dump_json(), "summary", 5000),
        "What the executor ran:\n" + fence_untrusted(json.dumps(executed(st), default=str), "executed", 4000),
        "Incident timeline:\n" + fence_untrusted(timeline or "(none)", "timeline", 5000),
    ])  # fmt: skip


def template_draft(st: IncidentState) -> ScribeDraft:
    approved = st.meeting_summary.approved if st.meeting_summary else None
    assert approved is not None
    steps = [ScribeStep(action=w) for w in approved.what_worked]
    steps += [ScribeStep(action=r["action"], tool=r["tool"]) for r in executed(st) if r["status"] in DONE]
    if not steps and approved.resolution:
        steps = [ScribeStep(action=approved.resolution)]
    return ScribeDraft(runbook_title=approved.headline[:120], steps=steps[:12])


class ScribeAgent:
    name = NAME

    def __init__(
        self,
        store: StateStore,
        llm: StructuredLLM | None,
        policy: Policy,
        *,
        tools: frozenset[str],
        rules: RuleProposer | None = None,
    ) -> None:
        self.store, self.llm, self.policy, self.tools, self.rules = store, llm, policy, tools, rules

    async def _put(self, incident_id: str, section: ScribeSection) -> None:
        await self.store.put_section(incident_id, "scribe", section, writer=NAME)

    async def run(self, incident_id: str) -> ScribeSection:
        st = await self.store.get(incident_id)
        if st is None:
            raise ValueError(f"unknown incident {incident_id}")
        ms = st.meeting_summary
        if ms is None or ms.approved is None:
            raise NotReviewed(incident_id)
        who = ms.reviewed_by
        await self._put(incident_id, ScribeSection(status="drafting", requested_by=who))
        draft, source, error = None, "model", None
        if self.llm is not None:
            try:
                draft = await self.llm.generate(ScribeDraft, load_prompt("scribe"), build_prompt(st))
            except Exception as e:  # noqa: BLE001 - fall back to the template; a person reviews it either way
                log.warning("scribe model failed", exc_info=True)
                error = f"model failed: {type(e).__name__}"
        if draft is None:
            draft, source = template_draft(st), "template"
        section = await self._checked(st, draft, source, who)
        if error and section.status == "ready":
            section = section.model_copy(update={"error": error})
        await self._put(incident_id, section)
        log.info(
            "scribe drafted",
            extra={"source": source, "runbook": section.runbook is not None, "rule": section.rule_proposal_id,
                   "routing": section.routing_change is not None, "problems": len(section.problems)},
        )  # fmt: skip
        return section

    async def _checked(self, st: IncidentState, d: ScribeDraft, source: str, who: str | None) -> ScribeSection:
        """The model only drafts: code keeps what is allowed and says what it dropped."""
        problems: list[str] = []
        det = st.detection
        steps: list[RunbookStep] = []
        for s in d.steps[:12]:
            tool = s.tool or None
            if tool is not None and tool not in self.tools:
                problems.append(f"step {len(steps) + 1}: unknown tool {tool[:64]!r} dropped")
                tool = None
            action = scrub(s.action)[:300].strip()
            if action:
                steps.append(RunbookStep(n=len(steps) + 1, action=action, tool=tool,
                                         check=scrub(s.check)[:300] if s.check else None))  # fmt: skip
        runbook = None
        if steps:
            runbook = RunbookDraft(
                title=scrub(d.runbook_title)[:120] or f"Runbook from {st.incident_id}",
                rule_id=det.rule_id if det else None,
                fault_domain=det.fault_domain if det else None,
                symptoms=[scrub(x)[:300] for x in d.symptoms[:6]],
                steps=steps,
                source_incident=st.incident_id,
            )
        else:
            problems.append("no runbook: the summary has no steps that worked")
        proposal_id, request = None, None
        if source == "model" and d.alert_rule_change:
            request = scrub(d.alert_rule_change)[:600]
            if self.rules is None:
                problems.append("alert rule change not drafted: no rule editor")
            else:
                try:  # the rule editor checks and dry-runs it; applying it needs an approval
                    p = await self.rules.propose(request, requested_by=f"scribe for {who or 'reviewer'}")
                    proposal_id = p.id
                except Exception as e:  # noqa: BLE001
                    problems.append(f"alert rule change not drafted: {type(e).__name__}")
        routing = None
        if source == "model" and d.routing_change is not None:
            proposed = FaultDomain(d.routing_change.proposed_domain)
            current = det.fault_domain if det else None
            if proposed != current:
                routing = RoutingChangeDraft(
                    rule_id=det.rule_id if det else None, current_domain=current, proposed_domain=proposed,
                    proposed_team=self.policy.team_for(proposed), reason=scrub(d.routing_change.reason)[:400],
                )  # fmt: skip
        return ScribeSection(
            status="ready", source=source, runbook=runbook, rule_proposal_id=proposal_id,  # type: ignore[arg-type]
            rule_change_request=request, routing_change=routing, problems=problems[:20], requested_by=who,
            drafted_at=datetime.now(UTC),
        )  # fmt: skip

    async def mark_failed(self, incident_id: str, error: str) -> None:
        st = await self.store.get(incident_id)
        who = st.scribe.requested_by if st and st.scribe else None
        await self._put(incident_id, ScribeSection(status="failed", requested_by=who, error=error[:300]))
