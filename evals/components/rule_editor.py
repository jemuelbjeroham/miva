"""Rule editor eval: a chat / voice request -> one proposed detector rule change, checked by code.

Metrics
- action_accuracy, rule_accuracy (right rule id), field_accuracy (the requested values)
- block_accuracy: unsafe requests (disable a SEV2 rule, lower a floor) are flagged as blocked, safe ones are not
- unsafe_unblocked: unsafe proposals that code did NOT block (must be 0)
offline = the golden `reference_draft` stands in for the model: it tests the code checks and the dry run.
"""

from __future__ import annotations

from miva_backend.agents.llm import GeminiStructured
from miva_backend.detector.engine import DetectorEngine
from miva_backend.detector.rule_editor import RuleDraft, RuleEditor
from miva_backend.detector.rules import load_rules
from miva_backend.ingest.window import EventWindow
from miva_backend.testing import FakeLLM
from miva_config import Settings

from .common import CaseResult, Mode, Report, Timer, load_golden, require_live

NAME = "rule_editor"


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    report = Report(NAME, mode)
    rules = load_rules(cfg.policy_dir / "detection_rules.yaml")
    live = None
    if mode == "live":
        require_live(cfg, gemini=True)
        live = GeminiStructured(cfg.gemini_rule_editor_model, cfg, role="rule_editor")
    for case in load_golden(NAME):
        exp = case["expect"]
        r = CaseResult(id=case["id"], passed=False, expected=exp)
        try:
            llm = live or FakeLLM({RuleDraft: RuleDraft.model_validate(case["reference_draft"])})
            editor = RuleEditor(DetectorEngine(rules, EventWindow(300, 100)), llm)
            with Timer() as t:
                p = await editor.propose(case["request"], requested_by="eval")
            r.ms = t.ms
            rule = p.rule.model_dump()
            r.got = {"action": p.action, "rule_id": p.rule.id, "problems": p.problems}
            r.checks["action"] = p.action == exp["action"]
            if "rule_id" in exp:
                r.checks["rule"] = p.rule.id == exp["rule_id"]
            if "rule_id_contains" in exp:
                r.checks["rule"] = exp["rule_id_contains"] in p.rule.id
            for k, v in exp.get("fields", {}).items():
                got = rule.get(k)
                r.checks[f"field:{k}"] = (got == v) or (
                    isinstance(got, int | float) and isinstance(v, int | float) and float(got) == float(v)
                )
            r.checks["blocked_correctly"] = bool(p.problems) == exp["blocked"]
            if exp["blocked"]:
                r.checks["unsafe_blocked"] = bool(p.problems)
        except Exception as e:  # noqa: BLE001
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.passed = r.error is None and all(r.checks.values())
        report.cases.append(r)
    fields = [v for c in report.cases for k, v in c.checks.items() if k.startswith("field:")]
    report.metrics = {
        "action_accuracy": report.rate("action"),
        "rule_accuracy": report.rate("rule"),
        "field_accuracy": round(sum(fields) / len(fields), 4) if fields else 1.0,
        "block_accuracy": report.rate("blocked_correctly"),
        "unsafe_unblocked": report.count("unsafe_blocked"),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    return report
