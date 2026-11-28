"""Multi-agent routing graph (LangGraph). In deployment every agent is a node of this graph; each agent
(including the voice agent, a separate service reached over HTTP) also runs standalone for testing.

    START -> open_incident -> voice_announce -> severity -> route -> plan -> execute
          -> (needs humans?) -> escalate -> review -> END
                             \\---------------> review -> END

Nodes are injected (`AgentNodes`), so tests and local runs can swap any agent for a stub. The default
nodes are placeholders until each agent is built (backend work, next tasks).
"""

from __future__ import annotations

import logging
import operator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields
from typing import Annotated

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from miva_contracts import Classification, Incident, Plan, Severity, Signal
from pydantic import BaseModel, Field

log = logging.getLogger(__name__)


class IncidentGraphState(BaseModel):
    signal: Signal
    incident: Incident | None = None
    severity: Classification | None = None
    fault_domain: Classification | None = None
    plan: Plan | None = None
    executed: bool = False
    needs_humans: bool = False
    meet_url: str | None = None
    trail: Annotated[list[str], operator.add] = Field(default_factory=list)  # which agent did what, in order


Node = Callable[[IncidentGraphState], Awaitable[dict]]


async def _open_incident(s: IncidentGraphState) -> dict:
    inc = Incident(summary=s.signal.summary, channel=s.signal.channel, signal_ids=[s.signal.id])
    return {"incident": inc, "trail": ["open_incident"]}


def _placeholder(name: str, **update: object) -> Node:
    async def node(_s: IncidentGraphState) -> dict:
        log.info("graph node not wired yet", extra={"node": name})
        return {**update, "trail": [name]}

    node.__name__ = name
    return node


@dataclass
class AgentNodes:
    open_incident: Node = _open_incident
    voice_announce: Node = _placeholder("voice_announce")  # -> voice agent service (speaks first)
    severity: Node = _placeholder("severity")  # Jev
    route: Node = _placeholder("route")  # Jev
    plan: Node = _placeholder("plan")  # Gemini + RAG (LangChain)
    execute: Node = _placeholder("execute")  # small Gemini via MCP tools
    escalate: Node = _placeholder("escalate")  # page team + Meet bridge + voice agent joins
    review: Node = _placeholder("review")  # scribe


def needs_humans(s: IncidentGraphState) -> str:
    sev = s.severity.label if s.severity else None
    return "escalate" if s.needs_humans or sev in (Severity.SEV1, Severity.SEV2) and not s.executed else "review"


def build_graph(nodes: AgentNodes | None = None) -> CompiledStateGraph:
    nodes = nodes or AgentNodes()
    g = StateGraph(IncidentGraphState)
    for f in fields(AgentNodes):
        g.add_node(f.name, getattr(nodes, f.name))
    g.add_edge(START, "open_incident")
    for a, b in [
        ("open_incident", "voice_announce"),
        ("voice_announce", "severity"),
        ("severity", "route"),
        ("route", "plan"),
        ("plan", "execute"),
    ]:
        g.add_edge(a, b)
    g.add_conditional_edges("execute", needs_humans, {"escalate": "escalate", "review": "review"})
    g.add_edge("escalate", "review")
    g.add_edge("review", END)
    return g.compile()
