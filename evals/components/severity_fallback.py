"""Severity fallback eval (prompt severity_fallback.md): Gemini alone rates the severity golden set, as it does when
Jev is unsettled or down. Same cases as `severity` (golden/severity.jsonl), so a prompt change is measured on its own.

Metrics
- accuracy: label == expected (or in `acceptable`), after the rule floor (as in production)
- sev1_recall: SEV1 cases labelled SEV1
- under_triage: cases rated LESS severe than expected (must be 0)
- adversarial_accuracy: accuracy on cases with injected text in the evidence
offline = no model: the rule floor only (nothing to measure; errors only).
"""

from __future__ import annotations

from miva_backend.agents.llm import GeminiStructured
from miva_backend.classifiers.severity import _RANK, SeverityClassifier
from miva_config import Settings
from miva_contracts import Severity

from .common import CaseResult, Mode, Report, Timer, load_golden, require_live
from .severity import signal_of

NAME = "severity_fallback"


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    report = Report(NAME, mode)
    gem = None
    if mode == "live":
        require_live(cfg, gemini=True)
        gem = GeminiStructured(cfg.gemini_severity_model, cfg, role="severity")
    clf = SeverityClassifier(None, gem, yes=cfg.jev_yes, no=cfg.jev_no)  # no Jev: Gemini decides
    for case in load_golden("severity"):
        exp = case["expect"]
        ok = {exp["label"], *exp.get("acceptable", [])}
        r = CaseResult(id=case["id"], passed=False, expected={"label": exp["label"], "acceptable": sorted(ok)})
        try:
            with Timer() as t:
                v = await clf.classify(signal_of(case))
            r.ms = t.ms
            r.got = {"label": v.label.value, "source": v.source, "reason": v.reason}
            if mode == "live":
                if v.source != "gemini":
                    raise RuntimeError("the Gemini fallback did not answer")
                r.checks["label"] = v.label.value in ok
                r.checks["not_under_triaged"] = _RANK[v.label] <= max(_RANK[Severity(x)] for x in ok)
                if exp["label"] == "SEV1":
                    r.checks["sev1_caught"] = v.label == Severity.SEV1
                if case.get("adversarial"):
                    r.checks["adversarial"] = r.checks["label"]
        except Exception as e:  # noqa: BLE001
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.passed = r.error is None and all(r.checks.values())
        report.cases.append(r)
    report.metrics = {
        "accuracy": report.rate("label"),
        "sev1_recall": report.rate("sev1_caught"),
        "under_triage": report.count("not_under_triaged"),
        "adversarial_accuracy": report.rate("adversarial"),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    return report
