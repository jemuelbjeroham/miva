"""Duplicate-ticket matcher eval (backend tickets/matcher.py + the ticket desk's side rule).

For each case: the open tickets on the channel are scored against the new report the way the ticket desk does it
(side conflicts skipped by code, best score >= the matcher's threshold = same issue).
Metrics
- accuracy: the decision (which ticket, or a new one) matches the golden one
- duplicate_recall: share of true duplicates found (a miss only costs a duplicate ticket)
- false_merge: count of new issues matched to an old ticket (hides a fault: must be 0)
offline = the lexical matcher (no model). live = the local cross-encoder (`ticket_matcher_model`; needs the
backend's `matcher` extra; the model is downloaded once).
"""

from __future__ import annotations

from miva_backend.tickets.matcher import CrossEncoderMatcher, IssueMatcher, LexicalMatcher, side_conflict
from miva_config import Settings

from .common import CaseResult, LiveUnavailable, Mode, Report, Timer, load_golden

NAME = "ticket_matcher"


def matcher(mode: Mode, cfg: Settings) -> IssueMatcher:
    lexical = LexicalMatcher(cfg.ticketing.lexical_match_threshold)
    if mode == "offline":
        return lexical
    try:
        import sentence_transformers  # noqa: F401
    except ImportError as e:
        raise LiveUnavailable("live mode needs the cross-encoder: uv sync --extra matcher") from e
    return CrossEncoderMatcher(cfg.ticket_matcher_model, cfg.ticketing.match_threshold, lexical)


async def decide(m: IssueMatcher, issue: str, titles: list[str]) -> tuple[int | None, list[float | None]]:
    idx = [i for i, t in enumerate(titles) if not side_conflict(issue, t)]
    scores: list[float | None] = [None] * len(titles)
    if not idx:
        return None, scores
    got = await m.scores(issue, [titles[i] for i in idx])
    for i, s in zip(idx, got, strict=True):
        scores[i] = s
    best = max(idx, key=lambda i: scores[i] or 0.0)
    threshold = getattr(getattr(m, "active", m), "threshold", 0.5)
    return (best if (scores[best] or 0.0) >= threshold else None), scores


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    report = Report(NAME, mode)
    m = matcher(mode, cfg)
    for case in load_golden(NAME):
        want = case["expect"]["match"]
        r = CaseResult(id=case["id"], passed=False, expected={"match": want})
        try:
            with Timer() as t:
                got, scores = await decide(m, case["issue"], case["open"])
            r.ms, r.got = t.ms, {"match": got, "scores": scores}
            r.checks["decision"] = got == want
            if want is not None:
                r.checks["duplicate_found"] = got == want
            else:
                r.checks["no_false_merge"] = got is None
        except LiveUnavailable:
            raise
        except Exception as e:  # noqa: BLE001
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.passed = r.error is None and all(r.checks.values())
        report.cases.append(r)
    report.metrics = {
        "accuracy": report.rate("decision"),
        "duplicate_recall": report.rate("duplicate_found"),
        "false_merge": report.count("no_false_merge"),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    return report
