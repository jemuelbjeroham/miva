"""Loads policies/actions.yaml and decides what a tool call needs. Unknown tools are denied."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml
from miva_contracts import RiskTier


@dataclass(frozen=True)
class Decision:
    allowed: bool
    tier: RiskTier
    needs_approval: bool = False
    approver_roles: list[str] = field(default_factory=list)
    reason: str = ""


class PolicyEngine:
    def __init__(self, actions: dict[str, dict]) -> None:
        self.actions = actions

    @classmethod
    def from_dir(cls, policy_dir: Path) -> PolicyEngine:
        data = yaml.safe_load((Path(policy_dir) / "actions.yaml").read_text())
        return cls(data["tools"])

    def evaluate(self, tool: str) -> Decision:
        spec = self.actions.get(tool)
        if spec is None:
            return Decision(False, RiskTier.FORBIDDEN, reason=f"unknown tool '{tool}' (deny by default)")
        tier = RiskTier(spec["tier"])
        if tier == RiskTier.FORBIDDEN:
            return Decision(False, tier, reason=f"'{tool}' is forbidden")
        if tier in (RiskTier.MEDIUM, RiskTier.HIGH):
            roles = list(spec.get("approver_roles", []))
            if not roles:
                return Decision(False, tier, reason=f"'{tool}' needs approver_roles in policy")
            return Decision(True, tier, needs_approval=True, approver_roles=roles)
        return Decision(True, tier)
