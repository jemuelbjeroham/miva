"""Executor agent: runs the incident's troubleshooting plan step by step through the MIVA MCP server.

    for each step, in order:
        no tool / a tool the executor may not call / arguments unknown -> "manual" (for a person on the bridge)
        arguments: filled by code (channel from the incident, seat, enum values the step names); only what code
                   cannot fill is asked of a small Gemini model, then checked against the tool's schema. For an
                   action, the model never picks an enum value (which system to restart): the step must name it
        call the tool via MCP as agent "executor" (dispatcher: access, tier, kill switch, limits, audit)
            read-only               -> runs at once
            any action              -> pending_approval: the SRE console shows Approve / Reject; wait for it
        result: rejected / expired / denied -> stop ("stopped": a person or a guardrail said no; no re-plan)
                tool failed / result not what the plan expected -> stop ("handed_back": re-plan)
                otherwise -> "done", next step

Every step change is written to the incident's `execution` section (Redis: the consoles, MIVA on the bridge and
the other agents see it live) and to MIVA's activity feed. The executor never chooses a tool: the plan does, and
the plan's tools were checked against policies/actions.yaml when it was made. Tool output and the plan's text are
UNTRUSTED (fenced for the model, rendered as text).

Runs standalone: `await ExecutorAgent(...).run(incident_id)`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from miva_contracts import ActionResult, RiskTier
from miva_contracts.console import PendingApproval
from miva_contracts.incident import (
    ExecutionSection,
    IncidentState,
    StepRun,
    TroubleshootStep,
)
from miva_contracts.untrusted import fence_untrusted
from miva_observability import get_logger
from pydantic import BaseModel, Field

from ..activity.feed import Activity, NullActivity
from ..approvals import ApprovalWaiters
from ..clients.mcp import ToolCatalog
from ..state.store import StateStore
from .llm import StructuredLLM, load_prompt
from .meeting_manager import incident_facts

log = get_logger(__name__)
NAME = "executor_agent"
AGENT = "executor_agent"  # how the activity feed names it (its code name)
SYSTEM = "miva_system"  # the approval gate is MIVA's code, not the executor's choice
SEAT = "miva:executor"
CLIENT_ARGS = {"incident_id"}  # filled by the MCP client: the incident the call is filed under
SEAT_ARGS = {"requested_by", "reported_by"}  # transport identity: the executor itself, never a model's choice
Scalar = str | int | float | bool | None


class StepArgs(BaseModel):
    """What the small model fills in: the arguments code could not."""

    args_json: str = Field(max_length=2000, description="A JSON object: argument name -> value.")


class StepCheck(BaseModel):
    """The small model's check of a step's result against what the plan expected. The observation comes first, so
    the verdict is written after (and from) what the result actually shows."""

    observation: str = Field(max_length=300, description="One sentence: what the result shows, with the values.")
    matches: bool = Field(description="Does that observation show what the plan expected?")


@dataclass(frozen=True)
class ExecutorLimits:
    approval_wait_s: float = 150.0
    output_chars: int = 600


def _enum(spec: dict[str, Any]) -> list[str]:
    """Allowed values of a string argument: `enum`, or a `^(a|b|c)$` pattern (how the MCP tools declare them)."""
    if isinstance(spec.get("enum"), list):
        return [str(v) for v in spec["enum"]]
    for s in [spec, *spec.get("anyOf", [])]:
        m = re.fullmatch(r"\^\(([\w|-]+)\)\$", str(s.get("pattern", "")))
        if m:
            return m.group(1).split("|")
    return []


def _types(spec: dict[str, Any]) -> set[str]:
    types = {spec.get("type")} | {s.get("type") for s in spec.get("anyOf", [])}
    return {t for t in types if t}


def _valid(value: Any, spec: dict[str, Any]) -> bool:
    if value is None:
        return "null" in _types(spec)
    if isinstance(value, bool):
        return "boolean" in _types(spec)
    if isinstance(value, int | float):
        return bool({"integer", "number"} & _types(spec))
    if not isinstance(value, str) or len(value) > 500:
        return False
    allowed = _enum(spec)
    if allowed:
        return value in allowed
    patterns = [s.get("pattern") for s in [spec, *spec.get("anyOf", [])] if s.get("pattern")]
    return "string" in _types(spec) and all(re.fullmatch(p.strip("^$"), value) for p in patterns)


def fill_args(step: TroubleshootStep, schema: dict[str, Any], st: IncidentState) -> tuple[dict[str, Scalar], list[str]]:
    """Arguments code can fill without a model, and the required ones still missing."""
    props: dict[str, dict] = schema.get("properties") or {}
    required = [r for r in schema.get("required") or [] if r not in CLIENT_ARGS]
    text = f"{step.action} {step.why}".lower()
    args: dict[str, Scalar] = {}
    for name, spec in props.items():
        if name in CLIENT_ARGS:
            continue
        if name in SEAT_ARGS:
            args[name] = SEAT
        elif name == "channel" and st.channel:
            args[name] = st.channel
        elif allowed := _enum(spec):
            hits = [v for v in allowed if re.search(rf"\b{re.escape(v.lower())}\b", text)]
            if len(hits) == 1:
                args[name] = hits[0]
    return args, [r for r in required if r not in args]


def excerpt(res: ActionResult, limit: int) -> str:
    body = res.output if res.ok else {"error": res.error}
    text = json.dumps(body, default=str, separators=(",", ":"))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _now() -> datetime:
    return datetime.now(UTC)


class ExecutorAgent:
    name = NAME

    def __init__(
        self,
        store: StateStore,
        tools: ToolCatalog,
        *,
        waiters: ApprovalWaiters,
        tiers: dict[str, str],
        activity: Activity | None = None,
        llm: StructuredLLM | None = None,
        limits: ExecutorLimits = ExecutorLimits(),
    ) -> None:
        self.store, self.tools, self.waiters, self.tiers = store, tools, waiters, tiers
        self.activity = activity or NullActivity()
        self.llm, self.limits = llm, limits

    async def _put(self, incident_id: str, section: ExecutionSection) -> None:
        await self.store.put_section(incident_id, "execution", section, writer=NAME)

    # ------------------------------------------------------------------ arguments
    async def _args(
        self, step: TroubleshootStep, schema: dict[str, Any], st: IncidentState
    ) -> tuple[dict[str, Scalar], list[str]]:
        args, missing = fill_args(step, schema, st)
        if not missing or self.llm is None:
            return args, missing
        props: dict[str, dict] = schema.get("properties") or {}
        action = self.tiers.get(step.tool or "", "medium") != "read_only"
        wanted = {
            k: v
            for k, v in props.items()
            if k not in args
            and k not in CLIENT_ARGS | SEAT_ARGS
            # what an action acts on (which system to restart, ...) must be named in the step: never a model's pick
            and not (action and _enum(v))
        }
        if not wanted:
            return args, missing
        user = "\n\n".join(
            [
                "Incident facts:\n" + fence_untrusted(json.dumps(incident_facts(st), default=str), "incident", 2000),
                "Plan step:\n" + fence_untrusted(f"{step.action}\nwhy: {step.why}", "plan_step", 800),
                f"Tool: {step.tool}",
                "Arguments already set by code (do not repeat them): " + json.dumps(args),
                "Arguments to fill (JSON schema): " + json.dumps(wanted)[:3000],
                "Required: " + ", ".join(missing),
            ]
        )
        try:
            out = await self.llm.generate(StepArgs, load_prompt("executor"), user)
            proposed = json.loads(out.args_json)
        except Exception as e:  # noqa: BLE001 - unknown arguments make the step manual
            log.warning("executor could not fill arguments", extra={"tool": step.tool, "error": repr(e)[:200]})
            return args, missing
        if not isinstance(proposed, dict):
            return args, missing
        for k, v in proposed.items():
            if k in wanted and _valid(v, wanted[k]):  # never overrides what code set; invalid values are dropped
                args[k] = v
        dropped = sorted(set(proposed) - set(args))
        if dropped:
            log.warning("executor arguments dropped", extra={"tool": step.tool, "dropped": dropped[:8]})
        return args, [r for r in missing if r not in args]

    async def _check(self, step: TroubleshootStep, output: str) -> StepCheck | None:
        if self.llm is None or not step.expected:
            return None
        user = "\n\n".join(
            [
                "Plan step:\n" + fence_untrusted(step.action, "plan_step", 400),
                "Expected:\n" + fence_untrusted(step.expected, "expected", 400),
                "Tool result:\n" + fence_untrusted(output, "tool_output", self.limits.output_chars + 100),
            ]
        )
        try:
            return await self.llm.generate(StepCheck, load_prompt("executor_check"), user)
        except Exception as e:  # noqa: BLE001 - no check: the tool's own ok decides
            log.warning("executor step check failed", extra={"tool": step.tool, "error": repr(e)[:200]})
            return None

    # ------------------------------------------------------------------ approvals
    async def _await_decision(
        self, incident_id: str, run: StepRun, res: ActionResult, section: ExecutionSection
    ) -> tuple[ActionResult, str]:
        pending = res.pending
        assert pending is not None
        tier = pending.risk_tier or RiskTier(self.tiers.get(run.tool or "", "medium"))
        run.status, run.approval_token, section.status = "waiting_approval", pending.token, "waiting_approval"
        self.waiters.expect(pending.token)
        await self._put(incident_id, section)
        card = PendingApproval(**pending.model_dump(exclude={"risk_tier"}), risk_tier=tier)
        item = await self.activity.note(
            incident_id,
            SYSTEM,
            f"awaiting approval: {run.tool} (step {run.n}) on the SRE console",
            outcome="pending_approval",
            tool=run.tool,
            detail=pending.readback,
            step=run.n,
            approval=card,
        )
        await self.store.add_timeline(incident_id, NAME, f"step {run.n} {run.tool} waiting for approval")
        left = (pending.expires_at - _now()).total_seconds() + 2
        decided = await self.waiters.wait(pending.token, min(self.limits.approval_wait_s, left))
        section.status = "running"
        if decided is None:
            log.info("executor approval expired", extra={"tool": run.tool, "step": run.n})
            decided = ActionResult(ok=False, tool=run.tool or "?", status="expired", error="nobody decided in time")
        else:
            run.decided_by = self.waiters.decided_by.pop(pending.token, None)
            verb = "approved" if decided.status not in ("rejected", "refused") else decided.status
            if run.decided_by:
                await self.store.add_timeline(incident_id, NAME, f"step {run.n} {run.tool} {verb} by {run.decided_by}")
        return decided, item.id

    async def abandon(self, incident_id: str, reason: str) -> ExecutionSection | None:
        """The run was cut off (time budget, crash): never leave it showing "running" / "waiting for approval"."""
        st = await self.store.get(incident_id)
        ex = st.execution if st else None
        if ex is None:
            return None
        for r in ex.steps:
            if r.status in ("pending", "running", "waiting_approval"):
                r.status = "skipped"
        ex.status, ex.current, ex.finished_at = "failed", None, _now()
        ex.reason = f"execution cut off: {reason}"[:600]
        await self._put(incident_id, ex)
        await self.activity.note(incident_id, AGENT, ex.reason, outcome="failed")
        log.warning("execution abandoned", extra={"reason": reason})
        return ex

    # ------------------------------------------------------------------ run
    async def run(
        self, incident_id: str, requested_by: str = "controller", *, resume: bool = False
    ) -> ExecutionSection:
        """`resume`: the last run of this plan revision stopped at a step a person did not approve in time (or
        rejected), and a person asked MIVA to ask again: the steps before it keep their results, the run starts at
        that step (a NEW approval: the old token is never reused)."""
        st = await self.store.get(incident_id)
        if st is None:
            raise ValueError(f"unknown incident {incident_id}")
        ts = st.troubleshooting
        if ts is None or ts.status != "ready" or ts.plan is None:
            section = ExecutionSection(
                status="failed", reason="no troubleshooting plan to run", requested_by=requested_by
            )
            await self._put(incident_id, section)
            return section
        plan = ts.plan
        prior, start = st.execution, None
        if resume and prior is not None and prior.status == "stopped" and prior.plan_revision == ts.revision:
            start = next((r.n for r in prior.steps if r.status in ("expired", "rejected")), None)
        section = ExecutionSection(
            status="running",
            plan_revision=ts.revision,
            requested_by=requested_by,
            steps=[StepRun(n=s.n, action=s.action, tool=s.tool, tier=self.tiers.get(s.tool or "")) for s in plan.steps],
            resumes=(prior.resumes + 1) if start is not None and prior is not None else 0,
        )
        if start is not None and prior is not None:
            kept = {r.n: r for r in prior.steps if r.n < start}
            section.steps = [kept.get(r.n, r) for r in section.steps]
        await self._put(incident_id, section)
        rev = f" (revision {ts.revision})" if ts.revision else ""
        if start is not None:
            tool = next((s.tool for s in plan.steps if s.n == start), None) or "the step"
            await self.activity.note(
                incident_id, AGENT, f"resuming the plan at step {start}: asking again for {tool}", outcome="running",
                detail=f"requested by {requested_by}", step=start,
            )  # fmt: skip
            await self.store.add_timeline(incident_id, NAME, f"resumed at step {start} ({tool}) by {requested_by}")
        else:
            await self.activity.note(
                incident_id, AGENT, f"running the plan{rev}: {len(plan.steps)} steps", outcome="running"
            )
        log.info("execution started", extra={"steps": len(plan.steps), "revision": ts.revision, "by": requested_by})
        specs = await self.tools.schemas()
        final: str | None = None
        for step, run in zip(plan.steps, section.steps, strict=True):
            if start is not None and run.n < start:  # ran before the stop: kept as it was
                continue
            if final is not None:
                run.status = "skipped"
                continue
            final, section.reason = await self._step(incident_id, st, step, run, specs, section) or (None, None)
        section.status = final or "done"  # type: ignore[assignment]
        section.current, section.finished_at = None, _now()
        await self._put(incident_id, section)
        counts = section.counts()
        ran = [r for r in section.steps if r.status not in ("manual", "skipped", "pending")]
        text = {
            "done": "plan run finished" if ran else "nothing in the plan MIVA can run: every step is for a person",
            "handed_back": "handed back to the troubleshooting agent",
            "stopped": "stopped",
        }.get(section.status, section.status)
        detail = ", ".join(f"{n} {k}" for k, n in sorted(counts.items()))
        await self.activity.note(
            incident_id,
            AGENT,
            f"{text}" + (f": {section.reason}" if section.reason else ""),
            outcome=("ok" if ran else "info")
            if section.status == "done"
            else "failed"
            if section.status == "handed_back"
            else "denied",
            detail=detail,
        )
        await self.store.add_timeline(incident_id, NAME, f"execution {section.status} ({detail})")
        log.info("execution finished", extra={"status": section.status, "steps": counts, "reason": section.reason})
        return section

    async def _step(
        self,
        incident_id: str,
        st: IncidentState,
        step: TroubleshootStep,
        run: StepRun,
        specs: dict[str, dict],
        section: ExecutionSection,
    ) -> tuple[str, str] | None:
        """Run one step. Returns (final status, reason) when execution must stop here, else None."""
        if not step.tool or step.tool not in specs:
            run.status = "manual"
            run.error = None if not step.tool else f"{step.tool} is not a tool the executor may run"
            await self._put(incident_id, section)
            await self.activity.note(
                incident_id, AGENT, f"step {run.n}: for a person: {step.action}", step=run.n, tool=step.tool
            )
            return None
        args, missing = await self._args(step, specs[step.tool], st)
        if missing:
            run.status, run.error = "manual", f"arguments unknown: {', '.join(missing)}"
            await self._put(incident_id, section)
            await self.activity.note(
                incident_id, AGENT, f"step {run.n}: left for a person ({run.error})", step=run.n, tool=step.tool
            )
            return None
        run.args, run.status, run.started_at, section.current = args, "running", _now(), run.n
        await self._put(incident_id, section)
        shown = {k: v for k, v in args.items() if k not in SEAT_ARGS}
        await self.activity.note(
            incident_id,
            AGENT,
            f"step {run.n}: {step.action}",
            outcome="running",
            tool=step.tool,
            detail=", ".join(f"{k}={v}" for k, v in shown.items()) or None,
            step=run.n,
        )
        res = await self.tools.call(step.tool, incident_id, dict(args))
        resolves = None
        if res.status == "pending_approval" and res.pending is not None:
            res, resolves = await self._await_decision(incident_id, run, res, section)
        stop: tuple[str, str] | None = None
        if res.status == "expired":
            run.status, run.error = "expired", (res.error or "nobody decided in time")[:300]
            stop = ("stopped", f"step {run.n} ({step.tool}): the approval expired, nobody decided in time")
        elif res.status in ("rejected", "refused"):
            run.status, run.error = "rejected", (res.error or res.status)[:300]
            stop = ("stopped", f"step {run.n} ({step.tool}) was {res.status}")
        elif res.status == "denied":
            run.status, run.error = "denied", (res.error or "denied")[:300]
            stop = ("stopped", f"step {run.n} ({step.tool}) was refused: {run.error}")
        elif not res.ok:
            run.status, run.error = "failed", (res.error or "failed")[:300]
            run.output = excerpt(res, self.limits.output_chars)
            stop = ("handed_back", f"step {run.n} ({step.tool}) failed: {run.error}")
        else:
            run.output = excerpt(res, self.limits.output_chars)
            check = await self._check(step, run.output)
            run.observation = check.observation if check else None
            if check is not None and not check.matches:
                run.status = "unexpected"
                stop = ("handed_back", f"step {run.n} ({step.tool}) did not show what the plan expected")
            else:
                run.status = "done"
        run.finished_at = _now()
        await self._put(incident_id, section)
        outcome = {"done": "ok", "rejected": "rejected", "expired": "rejected", "denied": "denied"}.get(
            run.status, "failed"
        )
        verb = {"expired": "approval expired, nobody decided in time"}.get(run.status, run.status)
        await self.activity.note(
            incident_id,
            SYSTEM if run.status == "expired" else AGENT,
            f"step {run.n}: {step.tool} {verb}",
            outcome=outcome,
            tool=step.tool,
            detail=run.observation or run.error or (run.output or "")[:200] or None,
            step=run.n,
            resolves=resolves,
        )
        await self.store.add_timeline(incident_id, NAME, f"step {run.n} {step.tool} {run.status}")
        log.info("step finished", extra={"step": run.n, "tool": step.tool, "status": run.status})
        return stop
