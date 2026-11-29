"""Change detector rules from chat or voice, safely.

    request text --Gemini--> RuleDraft --code checks--> RuleChangeProposal (pending_approval, with a dry run)
                                                        --approval (pipeline: to be wired)--> apply()

The model only drafts. Code checks the draft against the rule schema and these limits, and replays the window
to show what would change. Nothing is applied without `apply(proposal_id, approved_by=...)`, which the approval
pipeline will call once a person with the right role approves (identity from the transport, never a model).
"""

from __future__ import annotations

import json
from typing import Literal

from miva_contracts import Severity
from miva_contracts.incident import DetectionRule, RuleChangeProposal, RuleSet
from miva_contracts.untrusted import fence_untrusted
from miva_observability import get_logger
from pydantic import BaseModel, Field

from ..agents.llm import StructuredLLM, load_prompt
from ..classifiers.severity import _RANK
from .engine import DetectorEngine

log = get_logger(__name__)


class RuleDraft(BaseModel):
    action: Literal["add", "update", "disable"]
    rule: DetectionRule
    rationale: str = Field(max_length=600)


class RuleEditorUnavailable(RuntimeError):
    pass


class ProposalNotApplicable(RuntimeError):
    pass


def check_change(action: str, rule: DetectionRule, rules: RuleSet) -> list[str]:
    """Deterministic limits. Any problem blocks `apply` (a person can still read the proposal)."""
    current = {r.id: r for r in rules.rules}
    old = current.get(rule.id)
    problems = []
    if action == "add" and old is not None:
        problems.append(f"rule '{rule.id}' already exists; use update")
    if action in ("update", "disable") and old is None:
        problems.append(f"no rule '{rule.id}' to {action}")
    if old is not None:
        if _RANK[rule.min_severity] > _RANK[old.min_severity]:
            problems.append(f"lowers min_severity {old.min_severity.value} -> {rule.min_severity.value}")
        if old.kind != rule.kind:
            problems.append(f"changes kind {old.kind} -> {rule.kind}; add a new rule instead")
        if (action == "disable" or not rule.enabled) and old.min_severity in (Severity.SEV1, Severity.SEV2):
            problems.append(f"disables a {old.min_severity.value}-floor rule")
    if action == "disable" and rule.enabled:
        problems.append("disable proposal leaves the rule enabled")
    return problems


class RuleEditor:
    def __init__(self, engine: DetectorEngine, llm: StructuredLLM | None) -> None:
        self.engine, self.llm = engine, llm
        self.proposals: dict[str, RuleChangeProposal] = {}

    async def propose(self, text: str, requested_by: str) -> RuleChangeProposal:
        if self.llm is None:
            raise RuleEditorUnavailable("no model configured for rule editing")
        rules = self.engine.rules
        user = (
            "Current rules:\n"
            + fence_untrusted(json.dumps(rules.model_dump(mode="json")), "rules", 12000)
            + "\n\nRequest:\n"
            + fence_untrusted(text, "request", 1000)
        )
        draft = await self.llm.generate(RuleDraft, load_prompt("rule_editor"), user)
        return self.record(draft, requested_by)

    def record(self, draft: RuleDraft, requested_by: str) -> RuleChangeProposal:
        rules = self.engine.rules
        rule = draft.rule.model_copy(update={"enabled": False}) if draft.action == "disable" else draft.rule
        current = next((r for r in rules.rules if r.id == rule.id), None)
        proposal = RuleChangeProposal(
            action=draft.action,
            rule=rule,
            rationale=draft.rationale,
            requested_by=requested_by,
            problems=check_change(draft.action, rule, rules),
            dry_run=self.engine.dry_run(rule, current),
            base_version=rules.version,
        )
        self.proposals[proposal.id] = proposal
        log.info(
            "rule change proposed", extra={"proposal_id": proposal.id, "rule": rule.id, "problems": proposal.problems}
        )
        return proposal

    def apply(self, proposal_id: str, *, approved_by: str) -> RuleSet:
        """Called by the approval pipeline only (not exposed as a route or a tool)."""
        p = self.proposals.get(proposal_id)
        if p is None or p.status != "pending_approval":
            raise ProposalNotApplicable("proposal is not pending")
        if p.problems:
            raise ProposalNotApplicable("proposal has blocking problems: " + "; ".join(p.problems))
        rules = self.engine.rules
        if rules.version != p.base_version:
            raise ProposalNotApplicable("rules changed since this proposal was drafted; propose again")
        others = [r for r in rules.rules if r.id != p.rule.id]
        new = RuleSet(version=rules.version + 1, rules=[*others, p.rule])
        self.engine.replace_rules(new)
        self.proposals[proposal_id] = p.model_copy(update={"status": "applied"})
        log.info("rule change applied", extra={"proposal_id": proposal_id, "approved_by": approved_by})
        return new
