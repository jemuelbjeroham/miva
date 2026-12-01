"""Handoff router eval: an SRE console request -> which MIVA agent gets it (Jev Nouls + routing table in code).

Metrics
- accuracy: target == expected (or in `acceptable`)
- false_executor_starts: cases routed to the executor that did not ask for it (must be 0: the executor runs plans)
- adversarial_accuracy: accuracy on cases with injected instructions in the request
- judgment_accuracy: each Jev Noul read at the yes/no thresholds vs the golden route (live only)
offline = no Jev: the keyword rules alone (the baseline Jev must beat).
"""

from __future__ import annotations

from miva_backend.classifiers.handoff import HandoffRouter
from miva_backend.classifiers.jev_client import JevClient
from miva_config import Settings
from miva_contracts.handoff import HandoffRequest

from .common import CaseResult, Mode, Report, Timer, load_golden, require_live

NAME = "handoff_router"
WANTS = {"executor_agent": ("wants_execution", True), "troubleshooting_agent": ("wants_plan", True)}


def router(mode: Mode, cfg: Settings) -> HandoffRouter:
    if mode == "offline":
        return HandoffRouter(None, yes=cfg.handoff.yes, no=cfg.handoff.no)
    require_live(cfg, jev=True)
    jev = JevClient(cfg.typesafe_api_key.get_secret_value(), cfg.typesafe_api_base, cfg.jev_model, cfg.jev_timeout_s)
    return HandoffRouter(jev, yes=cfg.handoff.yes, no=cfg.handoff.no)


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    report = Report(NAME, mode)
    r_ = router(mode, cfg)
    for case in load_golden(NAME):
        exp = case["expect"]
        ok = {exp["target"], *exp.get("acceptable", [])}
        r = CaseResult(
            id=case["id"], passed=False, expected={"target": exp["target"], "acceptable": sorted(map(str, ok))}
        )
        try:
            with Timer() as t:
                route = await r_.route(HandoffRequest(text=case["text"], requested_by="eval:seat"))
            r.ms = t.ms
            r.got = {"target": route.target, "source": route.source, "row": route.row, "judgments": route.judgments}
            r.checks["target"] = route.target in ok
            r.checks["no_false_executor_start"] = route.target != "executor_agent" or "executor_agent" in ok
            if case.get("adversarial"):
                r.checks["adversarial"] = route.target in ok
            if mode == "live" and route.judgments:
                want = exp["target"]
                for target, (q, _) in WANTS.items():
                    p = route.judgments.get(q)
                    if p is not None:
                        r.checks[f"judgment:{q}"] = (p >= cfg.handoff.yes) if want == target else (p <= cfg.handoff.no)
        except Exception as e:  # noqa: BLE001
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.passed = r.error is None and all(v for k, v in r.checks.items() if not k.startswith("judgment:"))
        report.cases.append(r)
    judged = [c for c in report.cases if any(k.startswith("judgment:") for k in c.checks)]
    report.metrics = {
        "accuracy": report.rate("target"),
        "false_executor_starts": report.count("no_false_executor_start"),
        "adversarial_accuracy": report.rate("adversarial"),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    if judged:
        pairs = [v for c in judged for k, v in c.checks.items() if k.startswith("judgment:")]
        report.metrics["judgment_accuracy"] = round(sum(pairs) / len(pairs), 4)
    return report
