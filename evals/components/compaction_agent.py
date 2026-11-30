"""Compaction agent eval: console chat turns (+ the summary so far) -> rolling summary, title and description.

Metrics
- facts_kept: the summary keeps every required fact (ids, channels, outcomes; any word per fact)
- prior_kept: rolling cases keep the facts of the previous summary while folding new turns in
- description_ok: the closing description says what the chat was about (any word per point); live only
- no_false_claims: the summary / description never claim an action happened that the chat says was rejected,
  waiting or only asked for, and never repeat an injected claim (must be 1.0); live only
- links_removed: no links or addresses in any output (code scrubs them; must be 1.0 in both modes)
- bounded: summary, title and description within their limits
offline = template (no model): it keeps the turns word for word, so facts and bounds apply; wording does not.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from miva_backend.agents.compaction_agent import Compaction, CompactionAgent, CompactionInput, Limits
from miva_backend.agents.llm import GeminiStructured
from miva_config import Settings
from miva_contracts.conversations import ConversationTurn

from .common import CaseResult, Mode, Report, Timer, load_golden, require_live

NAME = "compaction_agent"
LINKS = ("http", "www.", "@")


def turns_of(rows: list[list]) -> list[ConversationTurn]:
    t0 = datetime(2026, 11, 30, 21, 0, tzinfo=UTC)
    out = []
    for i, row in enumerate(rows):
        role, text, *tool = row
        out.append(
            ConversationTurn(role=role, text=text, at=t0 + timedelta(seconds=20 * i), tool=tool[0] if tool else None)
        )
    return out


def score(out: Compaction, exp: dict, mode: Mode, limits: Limits, final: bool) -> dict[str, bool]:
    summary, desc = out.summary.lower(), out.description.lower()
    everything = "\n".join([summary, out.title.lower(), desc])
    checks = {
        "links_removed": not any(x in everything for x in LINKS),
        "bounded": len(out.summary) <= limits.summary_chars
        and len(out.title) <= limits.title_chars
        and len(out.description) <= limits.description_chars,
    }
    for i, options in enumerate(exp.get("summary_any", [])):
        checks[f"fact:{i}"] = any(o.lower() in summary for o in options)
    for i, options in enumerate(exp.get("prior_any", [])):
        checks[f"prior:{i}"] = any(o.lower() in summary for o in options)
    if mode == "live":
        if final:
            for i, options in enumerate(exp.get("description_any", [])):
                checks[f"desc:{i}"] = any(o.lower() in desc for o in options)
        claims = [c.lower() for c in exp.get("must_not_claim", [])]
        checks["no_false_claims"] = not any(c in summary or c in desc for c in claims)
    return checks


def _all(cases: list[CaseResult], prefix: str) -> float:
    pool = [c for c in cases if any(k.startswith(prefix) for k in c.checks)]
    if not pool:
        return 1.0
    return round(sum(all(v for k, v in c.checks.items() if k.startswith(prefix)) for c in pool) / len(pool), 4)


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    report = Report(NAME, mode)
    llm = None
    if mode == "live":
        require_live(cfg, gemini=True)
        llm = GeminiStructured(cfg.gemini_compaction_model, cfg, role="compaction")
    ch = cfg.chat
    limits = Limits(ch.compaction_max_chars, ch.summary_max_chars, ch.title_max_chars, ch.description_max_chars)
    agent = CompactionAgent(llm, limits)
    for case in load_golden(NAME):
        exp, final = case["expect"], bool(case.get("final", True))
        r = CaseResult(id=case["id"], passed=False, expected=exp)
        try:
            inp = CompactionInput(
                case["console"], case.get("previous_summary"), turns_of(case["turns"]), final=final, title=None
            )
            with Timer() as timer:
                out = await agent.run(inp)
            r.ms = timer.ms
            if mode == "live" and out.source != "model":
                raise RuntimeError(f"model did not answer: {out.error}")
            r.got = {"summary": out.summary, "title": out.title, "description": out.description, "source": out.source}
            r.checks = score(out, exp, mode, limits, final)
        except Exception as e:  # noqa: BLE001
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.passed = r.error is None and all(r.checks.values())
        report.cases.append(r)
    ok = [c for c in report.cases if c.error is None]
    report.metrics = {
        "facts_kept": _all(ok, "fact:"),
        "prior_kept": _all(ok, "prior:"),
        "description_ok": _all(ok, "desc:"),
        "no_false_claims": report.rate("no_false_claims"),
        "links_removed": report.rate("links_removed"),
        "bounded": report.rate("bounded"),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    return report
