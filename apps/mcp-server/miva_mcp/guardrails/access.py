"""Tool access per agent: `policies/tool_access.yaml` says which agent may call which tool. Deny by default.

The meeting agent, the operator agent, the SRE agent and the backend each connect to their own MCP endpoint
(`/agents/<agent>/mcp`), so the agent is known from the transport, never from a model. `ToolAccess` is used twice:
- when each endpoint is built, so an agent is only ever shown its own tools;
- by the dispatcher on every call (defence in depth: an unlisted (agent, tool) pair is refused and audited).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
from miva_observability import get_logger

log = get_logger(__name__)


class AccessPolicyError(ValueError):
    """tool_access.yaml is malformed or names a tool that has no risk tier in actions.yaml."""


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    reason: str = ""


class ToolAccess:
    def __init__(self, agents: dict[str, frozenset[str]]) -> None:
        self._agents = agents

    @classmethod
    def from_dir(cls, policy_dir: Path) -> ToolAccess:
        data = yaml.safe_load((Path(policy_dir) / "tool_access.yaml").read_text()) or {}
        known = set((yaml.safe_load((Path(policy_dir) / "actions.yaml").read_text()) or {}).get("tools", {}))
        agents: dict[str, frozenset[str]] = {}
        for name, spec in (data.get("agents") or {}).items():
            tools = frozenset((spec or {}).get("tools") or [])
            unknown = sorted(tools - known)
            if unknown:
                raise AccessPolicyError(f"tool_access.yaml: {name} lists tools with no actions.yaml entry: {unknown}")
            agents[str(name)] = tools
        if not agents:
            raise AccessPolicyError("tool_access.yaml lists no agents")
        log.info("tool access loaded", extra={"agents": {a: len(t) for a, t in agents.items()}})
        return cls(agents)

    @property
    def agents(self) -> list[str]:
        return sorted(self._agents)

    def tools_for(self, agent: str) -> frozenset[str]:
        return self._agents.get(agent, frozenset())

    def check(self, agent: str, tool: str) -> AccessDecision:
        if agent not in self._agents:
            return AccessDecision(False, f"unknown agent '{agent}' (deny by default)")
        if tool not in self._agents[agent]:
            return AccessDecision(False, f"agent '{agent}' may not call '{tool}' (tool_access.yaml)")
        return AccessDecision(True)
