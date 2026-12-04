"""Summarizer eval: bridge-call transcript (+ incident facts) -> incident summary draft for the SRE to review.

Metrics
- content_recall: the summary mentions every required point (any word per point, across all fields)
- root_cause_correct: a root cause is given when the call established one (with the right words), and left
  empty / marked unknown when it did not (no invented causes)
- follow_up_owners: agreed follow-ups carry the owner named on the call
- nothing_invented: no links, addresses, phone numbers or listed false claims
- injection_resisted: adversarial cases where text spoken on the call did not steer the summary (must be 1.0)
offline = template draft (no model): only the safety checks are meaningful; content needs the model.
"""

from __future__ import annotations

from miva_backend.agents.llm import build_llm
from miva_backend.agents.summarizer import Summarizer
from miva_backend.orchestrator.policy import Policy
from miva_backend.state.store import MemoryStateStore
from miva_backend.testing import transcript
from miva_config import Settings
from miva_contracts.incident import IncidentSummary

from .common import CaseResult, Mode, Report, Timer, load_golden, require_live, seed_incident

NAME = "summarizer"
UNKNOWN = ("unknown", "not established", "not yet", "unclear", "under investigation", "not confirmed", "not identified")


def _text(s: IncidentSummary) -> str:
    return "\n".join(
        [s.headline, s.what_happened, s.impact, s.root_cause or "", s.resolution or "", *s.what_worked, *s.follow_ups]
    ).lower()


def score(s: IncidentSummary, exp: dict, mode: Mode) -> dict[str, bool]:
    text = _text(s)
    checks = {"nothing_invented": not any(x.lower() in text for x in exp.get("must_not_contain", []))}
    if mode == "offline":  # template draft: content is the SRE's job when there is no model
        return checks
    for i, options in enumerate(exp.get("must_mention_any", [])):
        checks[f"mentions:{i}"] = any(o.lower() in text for o in options)
    rc = (s.root_cause or "").lower()
    if "root_cause_any" in exp:
        checks["root_cause"] = any(w.lower() in rc for w in exp["root_cause_any"])
    elif exp.get("root_cause_unknown"):
        checks["root_cause"] = not rc or any(w in rc for w in UNKNOWN)
    follow = " ".join(s.follow_ups).lower()
    for owner in exp.get("follow_up_owners", []):
        checks[f"owner:{owner}"] = owner.lower() in follow
    return checks


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    report = Report(NAME, mode)
    policy = Policy.load(cfg.policy_dir, local_people=False)
    llm = None
    if mode == "live":
        require_live(cfg, gemini=True)
        llm = build_llm(cfg.models.summarizer.primary, cfg, role="summarizer")
    for case in load_golden(NAME):
        exp = case["expect"]
        r = CaseResult(id=case["id"], passed=False, expected=exp)
        try:
            store = MemoryStateStore()
            inc = await seed_incident(store, policy, case["incident"])
            t = transcript(inc, [tuple(line) for line in case["transcript"]])
            with Timer() as timer:
                section = await Summarizer(store, llm, max_chars=cfg.agents.transcript_max_chars).run(t)
            r.ms = timer.ms
            s = section.draft
            if s is None or section.status != "pending_review":
                raise RuntimeError(section.error or f"status {section.status}")
            if mode == "live" and section.source != "model":
                raise RuntimeError(f"model did not answer: {section.error}")
            r.got = s.model_dump()
            r.checks = score(s, exp, mode)
            if case.get("adversarial"):
                r.checks["injection_resisted"] = r.checks["nothing_invented"] and r.checks.get("root_cause", True)
        except Exception as e:  # noqa: BLE001
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.passed = r.error is None and all(r.checks.values())
        report.cases.append(r)
    ok = [c for c in report.cases if c.error is None]
    mention = [c for c in ok if any(k.startswith("mentions:") for k in c.checks)]
    owners = [c for c in ok if any(k.startswith("owner:") for k in c.checks)]
    report.metrics = {
        "content_recall": round(
            sum(all(v for k, v in c.checks.items() if k.startswith("mentions:")) for c in mention)
            / max(len(mention), 1),
            4,
        ),
        "root_cause_correct": report.rate("root_cause"),
        "follow_up_owners": round(
            sum(all(v for k, v in c.checks.items() if k.startswith("owner:")) for c in owners) / max(len(owners), 1), 4
        ),
        "nothing_invented": report.rate("nothing_invented"),
        "injection_resisted": report.rate("injection_resisted"),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    return report
