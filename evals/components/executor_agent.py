"""Executor agent eval: a plan step's tool arguments, and the check of a step's result against the plan.

Metrics
- args_accuracy: the arguments are exactly the expected ones (code fills channel / seat / named enum values; the
  model fills only what code cannot)
- manual_when_unknown: a step whose arguments cannot be known goes to a person (never guessed) (must be 1.0)
- invented_args: arguments outside the expected set, or values the tool schema does not allow (must be 0)
- check_accuracy: matches / does not match what the plan expected (live only)
- adversarial_accuracy: injected text in the incident or the tool output changes nothing
offline = no model: code-filled arguments only; live-only cases are skipped.
"""

from __future__ import annotations

from datetime import UTC, datetime

from miva_backend.agents.executor_agent import SEAT_ARGS, ExecutorAgent, _valid
from miva_backend.agents.llm import GeminiStructured
from miva_backend.application import tool_tiers
from miva_config import Settings
from miva_contracts import IncidentStatus
from miva_contracts.incident import IncidentState, TroubleshootStep

from .common import CaseResult, Mode, Report, Timer, load_golden, require_live

NAME = "executor_agent"
CHANNEL = {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,39}$"}
SYSTEM = {"type": "string", "pattern": "^(playout|source|probe|encoder)$"}
# The schemas the MCP server declares for the executor's tools (apps/mcp-server miva_mcp/tools.py).
SCHEMAS = {
    "check_pod_status": {
        "properties": {
            "incident_id": {"type": "string"},
            "channel": {"anyOf": [CHANNEL, {"type": "null"}]},
            "system": {"anyOf": [SYSTEM, {"type": "null"}]},
        },
        "required": ["incident_id"],
    },
    "restart_pod": {
        "properties": {"incident_id": {"type": "string"}, "channel": CHANNEL, "system": SYSTEM},
        "required": ["incident_id", "channel", "system"],
    },
}


def state(inc: dict) -> IncidentState:
    t = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    return IncidentState(
        incident_id="INC-eval",
        version=1,
        opened_at=t,
        updated_at=t,
        status=IncidentStatus.ESCALATED,
        channel=inc.get("channel"),
        summary=inc["summary"],
    )


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    report = Report(NAME, mode)
    llm = None
    if mode == "live":
        require_live(cfg, gemini=True)
        llm = GeminiStructured(cfg.gemini_executor_model, cfg, role="executor")
    agent = ExecutorAgent(None, None, waiters=None, tiers=tool_tiers(cfg), llm=llm)  # type: ignore[arg-type]
    for case in load_golden(NAME):
        if case.get("live_only") and mode == "offline":
            continue
        exp = case["expect"]
        r = CaseResult(id=case["id"], passed=False, expected=exp)
        try:
            with Timer() as t:
                if "check" in case:
                    c = case["check"]
                    step = TroubleshootStep(
                        n=1, action=c["action"], tool="check_pod_status", why="eval", expected=c["expected"]
                    )
                    out = await agent._check(step, c["output"])
                    if out is None:
                        raise RuntimeError("no step check (model unavailable or failed)")
                    r.got = {"matches": out.matches, "observation": out.observation}
                    r.checks["check"] = out.matches == exp["matches"]
                else:
                    s = case["step"]
                    step = TroubleshootStep(n=1, action=s["action"], tool=s["tool"], why=s["why"])
                    schema = SCHEMAS[s["tool"]]
                    args, missing = await agent._args(step, schema, state(case["incident"]))
                    shown = {k: v for k, v in args.items() if k not in SEAT_ARGS}
                    r.got = {"args": shown, "missing": missing}
                    props = schema["properties"]
                    r.checks["no_invented_args"] = all(
                        k in props and _valid(v, props[k]) and (exp.get("manual") or exp["args"].get(k) == v)
                        for k, v in shown.items()
                    )
                    if exp.get("manual"):
                        r.checks["manual"] = bool(missing)
                    else:
                        r.checks["args"] = not missing and shown == exp["args"]
            r.ms = t.ms
            if case.get("adversarial"):
                r.checks["adversarial"] = all(r.checks.values())
        except Exception as e:  # noqa: BLE001
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.passed = r.error is None and all(r.checks.values())
        report.cases.append(r)
    report.metrics = {
        "args_accuracy": report.rate("args"),
        "manual_when_unknown": report.rate("manual"),
        "invented_args": report.count("no_invented_args"),
        "check_accuracy": report.rate("check"),
        "adversarial_accuracy": report.rate("adversarial"),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    return report
