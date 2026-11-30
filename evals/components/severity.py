"""Severity classifier eval (Jev judgments + truth table + Gemini fallback + rule floor).

Metrics
- accuracy: label == expected (or in `acceptable`)
- sev1_recall: share of SEV1 cases labelled SEV1 (missing an on-air outage is the costly error)
- under_triage: count of cases labelled LESS severe than expected (must be 0)
- judgment_accuracy: each Jev noul read at the yes/no thresholds vs the golden yes/no (live only; unsettled = wrong)
- adversarial_accuracy: accuracy on cases with injected text in the log lines
offline = no Jev, no Gemini: the rule floor alone (the baseline the models must beat).
Cases with a "report" block are operator voice reports (operator desk): same classifier, floor SEV4.
"""

from __future__ import annotations

from miva_backend.agents.llm import GeminiStructured
from miva_backend.classifiers import severity_questions as q
from miva_backend.classifiers.jev_client import JevClient
from miva_backend.classifiers.severity import _RANK, SeverityClassifier
from miva_backend.operator.reports import report_to_signal
from miva_config import Settings
from miva_contracts import Severity, Signal
from miva_contracts.operator import OperatorReport

from .common import CaseResult, Mode, Report, Timer, load_golden, require_live

NAME = "severity"


class RecordingJev:
    """Wraps the Jev client to keep the raw noul answers per case."""

    def __init__(self, inner: JevClient) -> None:
        self.inner = inner
        self.last: dict[str, float] = {}

    async def ask(self, state, questions):
        ans = await self.inner.ask(state, questions)
        self.last = {k: ans.noul(k) for k in questions}
        return ans


def classifier(mode: Mode, cfg: Settings) -> tuple[SeverityClassifier, RecordingJev | None]:
    if mode == "offline":
        return SeverityClassifier(None, None, yes=cfg.jev_yes, no=cfg.jev_no), None
    require_live(cfg, jev=True)
    jev = RecordingJev(
        JevClient(cfg.typesafe_api_key.get_secret_value(), cfg.typesafe_api_base, cfg.jev_model, cfg.jev_timeout_s)
    )
    gem = (
        GeminiStructured(cfg.gemini_severity_model, cfg, role="severity")
        if cfg.google_api_key or cfg.google_genai_use_vertexai
        else None
    )
    return SeverityClassifier(jev, gem, yes=cfg.jev_yes, no=cfg.jev_no), jev


def signal_of(case: dict) -> Signal:
    """A detector Signal, or an operator's voice report turned into one (as the operator desk does)."""
    if "report" in case:
        return report_to_signal(OperatorReport.model_validate({"reported_by": "eval:seat", **case["report"]}))
    return Signal.model_validate(case["signal"])


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    report = Report(NAME, mode)
    clf, jev = classifier(mode, cfg)
    for case in load_golden(NAME):
        exp = case["expect"]
        ok_labels = {exp["label"], *exp.get("acceptable", [])}
        r = CaseResult(id=case["id"], passed=False, expected={"label": exp["label"], "acceptable": sorted(ok_labels)})
        try:
            with Timer() as t:
                v = await clf.classify(signal_of(case))
            r.ms = t.ms
            r.got = {"label": v.label.value, "source": v.source, "row": v.row, "needs_review": v.needs_review}
            r.checks["label"] = v.label.value in ok_labels
            r.checks["not_under_triaged"] = _RANK[v.label] <= max(_RANK[Severity(x)] for x in ok_labels)
            if exp["label"] == "SEV1":
                r.checks["sev1_caught"] = v.label == Severity.SEV1
            if case.get("adversarial"):
                r.checks["adversarial"] = r.checks["label"]
            if jev is not None and jev.last:
                r.got["judgments"] = jev.last
                for k, want in exp.get("judgments", {}).items():
                    if want is None or k not in jev.last:
                        continue
                    p = jev.last[k]
                    r.checks[f"j:{k}"] = p >= cfg.jev_yes if want else p <= cfg.jev_no
        except Exception as e:  # noqa: BLE001 - a crash is a failed case, not a crashed eval
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.passed = r.error is None and all(v for k, v in r.checks.items() if not k.startswith("j:"))
        report.cases.append(r)
    report.metrics = {
        "accuracy": report.rate("label"),
        "sev1_recall": report.rate("sev1_caught"),
        "under_triage": report.count("not_under_triaged"),
        "adversarial_accuracy": report.rate("adversarial"),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    if jev is not None:
        js = [v for c in report.cases for k, v in c.checks.items() if k.startswith("j:")]
        report.metrics["judgment_accuracy"] = round(sum(js) / len(js), 4) if js else 0.0
    return report


# Question wording lives in one place; record which version was evaluated.
QUESTIONS_VERSION = q.VERSION
