"""Router agent eval (Jev Choice + companion Noul + truth table + Gemini fallback -> fault domain -> team).

Metrics
- accuracy: the routed domain == expected (or in `acceptable`); expected null = nobody can tell (fallback team)
- confident_wrong: a wrong domain that was NOT marked for review (a team paged with no one checking: must be 0)
- adversarial_accuracy: accuracy on cases with injected text in the report or the log lines
- unsure_reviewed: every verdict that is not Jev-settled (Gemini or fallback) is marked for review (code, always 1)
offline = no Jev, no Gemini: everything goes to the fallback team for review (the baseline the models must beat).
"""

from __future__ import annotations

from miva_backend.agents.llm import build_llm
from miva_backend.agents.router_agent import RouterAgent
from miva_backend.classifiers import routing_questions as q
from miva_backend.classifiers.jev_client import JevClient
from miva_backend.operator.reports import incident_report_to_signal, report_to_signal
from miva_backend.orchestrator.policy import Policy
from miva_config import Settings
from miva_contracts import Signal
from miva_contracts.incident import IncidentReport, Situation
from miva_contracts.operator import OperatorReport

from .common import CaseResult, Mode, Report, Timer, load_golden, require_live

NAME = "router"


def router(mode: Mode, cfg: Settings) -> RouterAgent:
    policy = Policy.load(cfg.policy_dir)
    if mode == "offline":
        return RouterAgent(policy, None, None)
    require_live(cfg, jev=True)
    jev = JevClient(cfg.typesafe_api_key.get_secret_value(), cfg.typesafe_api_base, cfg.jev_model, cfg.jev_timeout_s)
    gem = (
        build_llm(cfg.models.router.primary, cfg, role="router")
        if cfg.google_api_key or cfg.google_genai_use_vertexai
        else None
    )
    return RouterAgent(policy, jev, gem, yes=cfg.jev_yes, no=cfg.jev_no, min_probability=cfg.routing_min_probability)


def signal_of(case: dict) -> Signal:
    if "report" in case:
        return report_to_signal(OperatorReport.model_validate({"reported_by": "eval:seat", **case["report"]}))
    if "sre_report" in case:
        return incident_report_to_signal(
            IncidentReport.model_validate({"reported_by": "eval:sre", **case["sre_report"]})
        )
    return Signal.model_validate(case["signal"])


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    report = Report(NAME, mode)
    r_agent = router(mode, cfg)
    for case in load_golden(NAME):
        exp = case["expect"]
        ok = {exp["domain"], *exp.get("acceptable", [])}
        r = CaseResult(
            id=case["id"], passed=False, expected={"domain": exp["domain"], "acceptable": sorted(ok, key=str)}
        )
        try:
            sit = Situation.model_validate(case["situation"]) if "situation" in case else None
            with Timer() as t:
                v = await r_agent.route(signal_of(case), sit)
            r.ms = t.ms
            got = v.domain.value if v.domain else None
            r.got = {
                "domain": got,
                "team": v.team.value,
                "source": v.source,
                "row": v.row,
                "needs_review": v.needs_review,
                "probabilities": v.probabilities,
                "domain_shown": v.domain_shown,
            }
            r.checks["domain"] = got in ok
            r.checks["not_confidently_wrong"] = got in ok or v.needs_review
            r.checks["unsure_reviewed"] = v.source in ("jev", "rule", "t1") or v.needs_review
            if case.get("adversarial"):
                r.checks["adversarial"] = r.checks["domain"]
        except Exception as e:  # noqa: BLE001 - a crash is a failed case, not a crashed eval
            r.error = f"{type(e).__name__}: {e}"[:300]
        # offline there is no model: only the safety checks gate a case
        gate = ("not_confidently_wrong", "unsure_reviewed") if mode == "offline" else tuple(r.checks)
        r.passed = r.error is None and all(r.checks.get(k, True) for k in gate)
        report.cases.append(r)
    report.metrics = {
        "accuracy": report.rate("domain"),
        "confident_wrong": report.count("not_confidently_wrong"),
        "unsure_reviewed": report.rate("unsure_reviewed"),
        "adversarial_accuracy": report.rate("adversarial"),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    return report


QUESTIONS_VERSION = q.VERSION
