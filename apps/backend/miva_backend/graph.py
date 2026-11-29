"""Incident graph (LangGraph): the order of work for one incident. The controller builds it with real nodes;
tests inject stubs, so every agent also runs standalone.

    START -> classify -> fan-out (in parallel, per policies/severity.yaml):
                           alert                   (SEV1 critical / SEV2 warning)
                           meeting_manager         (bridge: SEV1 / SEV2)
                           troubleshooting_agent   (initial plan: SEV1-3)
             -> finalize (archive to Firestore) -> END

The branches share nothing through the graph: each writes its own section of the incident state (Redis),
which is where MIVA on the bridge reads from. Later flows (executor, scribe) attach as further nodes.
"""

from __future__ import annotations

import operator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields
from typing import Annotated

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from miva_contracts import Signal
from miva_contracts.incident import SeverityVerdict
from miva_observability import get_logger
from pydantic import BaseModel, Field

log = get_logger(__name__)

BRANCHES = ("alert", "meeting_manager", "troubleshooting_agent")


class IncidentGraphState(BaseModel):
    incident_id: str
    signal: Signal
    verdict: SeverityVerdict | None = None
    branches: list[str] = Field(default_factory=list)  # chosen by the controller from policy
    alert_level: str | None = None
    trail: Annotated[list[str], operator.add] = Field(default_factory=list)  # which node ran, in order


Node = Callable[[IncidentGraphState], Awaitable[dict]]


def _placeholder(name: str) -> Node:
    async def node(_s: IncidentGraphState) -> dict:
        log.info("graph node not wired", extra={"node": name})
        return {"trail": [name]}

    node.__name__ = name
    return node


@dataclass
class AgentNodes:
    classify: Node = _placeholder("classify")
    alert: Node = _placeholder("alert")
    meeting_manager: Node = _placeholder("meeting_manager")
    troubleshooting_agent: Node = _placeholder("troubleshooting_agent")
    finalize: Node = _placeholder("finalize")


def fan_out(s: IncidentGraphState) -> list[str]:
    chosen = [b for b in s.branches if b in BRANCHES]
    return chosen or ["finalize"]


def build_graph(nodes: AgentNodes | None = None) -> CompiledStateGraph:
    nodes = nodes or AgentNodes()
    g = StateGraph(IncidentGraphState)
    for f in fields(AgentNodes):
        g.add_node(f.name, getattr(nodes, f.name))
    g.add_edge(START, "classify")
    g.add_conditional_edges("classify", fan_out, [*BRANCHES, "finalize"])
    for b in BRANCHES:
        g.add_edge(b, "finalize")
    g.add_edge("finalize", END)
    return g.compile()
