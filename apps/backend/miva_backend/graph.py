"""Incident graph (LangGraph): the order of work for one incident. The controller builds it with real nodes;
tests inject stubs, so every agent also runs standalone.

    START -> classify (severity) -> route (fault domain -> owning team: rule / T1 / Jev / Gemini / fallback)
          -> fan-out (in parallel, per policies/severity.yaml; the bridge and the call ladder use the routed team):
                           alert                   (SEV1 critical / SEV2 warning)
                           meeting_manager         (bridge: SEV1; SEV2 on request)
                           troubleshooting_agent   (SEV1-3: the remediation graph below)
                           caller_agent            (page: SEV1 / SEV2: phones the on-call ladder)
             -> finalize (archive to the graph) -> END

Remediation graph (the troubleshooting branch; also started on its own by a handoff to the executor):

    START -> plan (troubleshooting agent: evidence + RAG + past incidents -> plan)
               -> execute (executor: the plan step by step via MCP; actions wait for approval)   [if allowed]
                    -> replan (troubleshooting agent, with what ran) -> execute ...  [handed back, <= max_replans]
             -> END

The branches share nothing through the graph: each writes its own section of the incident state (Redis),
which is where the consoles and MIVA on the bridge read from.
"""

from __future__ import annotations

import operator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields
from typing import Annotated, Literal

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from miva_contracts import Signal
from miva_contracts.incident import SeverityVerdict
from miva_observability import get_logger
from pydantic import BaseModel, Field

log = get_logger(__name__)

BRANCHES = ("alert", "meeting_manager", "troubleshooting_agent", "caller_agent")


class IncidentGraphState(BaseModel):
    incident_id: str
    signal: Signal
    verdict: SeverityVerdict | None = None
    branches: list[str] = Field(default_factory=list)  # chosen by the controller from policy
    alert_level: str | None = None
    hold_bridge: bool = False  # provisional incident (duplicate question unanswered): no bridge until confirmed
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
    route: Node = _placeholder("route")
    alert: Node = _placeholder("alert")
    meeting_manager: Node = _placeholder("meeting_manager")
    troubleshooting_agent: Node = _placeholder("troubleshooting_agent")
    caller_agent: Node = _placeholder("caller_agent")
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
    g.add_edge("classify", "route")
    g.add_conditional_edges("route", fan_out, [*BRANCHES, "finalize"])
    for b in BRANCHES:
        g.add_edge(b, "finalize")
    g.add_edge("finalize", END)
    return g.compile()


# ================================================================== remediation: plan -> execute -> re-plan


class RemediationState(BaseModel):
    incident_id: str
    start: Literal["plan", "execute"] = "plan"  # execute: a plan is already posted (handoff to the executor)
    execute: bool = True  # policy (severity.yaml `execute`) and config allow running the plan
    max_replans: int = 1
    replans: int = 0
    requested_by: str = "controller"
    resume: bool = False  # continue the stopped run from the step whose approval expired / was rejected
    plan_ready: bool = False  # set by plan / replan
    outcome: str | None = None  # the executor's final status (ExecutionSection.status)
    trail: Annotated[list[str], operator.add] = Field(default_factory=list)


RNode = Callable[[RemediationState], Awaitable[dict]]


def _rplaceholder(name: str) -> RNode:
    async def node(_s: RemediationState) -> dict:
        log.info("remediation node not wired", extra={"node": name})
        return {"trail": [name]}

    node.__name__ = name
    return node


@dataclass
class RemediationNodes:
    plan: RNode = _rplaceholder("plan")
    execute: RNode = _rplaceholder("execute")
    replan: RNode = _rplaceholder("replan")


def first_step(s: RemediationState) -> str:
    return "execute" if s.start == "execute" and s.execute else "plan"


def after_plan(s: RemediationState) -> str:
    return "execute" if s.plan_ready and s.execute else END


def after_execute(s: RemediationState) -> str:
    return "replan" if s.outcome == "handed_back" and s.replans < s.max_replans else END


def build_remediation_graph(nodes: RemediationNodes | None = None) -> CompiledStateGraph:
    nodes = nodes or RemediationNodes()
    g = StateGraph(RemediationState)
    for f in fields(RemediationNodes):
        g.add_node(f.name, getattr(nodes, f.name))
    g.add_conditional_edges(START, first_step, ["plan", "execute"])
    g.add_conditional_edges("plan", after_plan, ["execute", END])
    g.add_conditional_edges("execute", after_execute, ["replan", END])
    g.add_conditional_edges("replan", after_plan, ["execute", END])
    return g.compile()
