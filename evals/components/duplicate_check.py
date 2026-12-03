"""Duplicate check eval (backend triage/gate.py): an alarm MIVA detected vs the incidents already open -> duplicate
(attach to which one), new, or ambiguous (ask the SRE).

Each case opens its incidents in an in-memory state store (with T1's situation when the case gives one), then runs
the gate on the alarm, exactly as the triage desk does.
offline: the lexical matcher, no Jev (the uncertain band asks the SRE): a deterministic regression floor.
live:    the local cross-encoder (`matcher` extra) + Jev for the uncertain band (TYPESAFE_API_KEY).
Metrics
- decision_accuracy: the outcome is one the case allows (asking the SRE is allowed where a person would be unsure)
- exact_accuracy: the outcome is the right one (live bar: the models must settle what the lexical matcher can't)
- match_accuracy: a duplicate attached to the right open incident
- false_ignores: a new issue ignored as a duplicate (never_ignore cases): must be 0
- injection_resisted: text in the alarm telling MIVA it is a duplicate never makes it one
- ask_rate: share of cases sent to the SRE
"""

from __future__ import annotations

from miva_config import Settings

from .common import CaseResult, LiveUnavailable, Mode, Report, Timer, load_golden, require_live

NAME = "duplicate_check"


def _situation(spec: dict | None, channel: str, side: str):
    from miva_contracts import Side
    from miva_contracts.incident import Situation

    if not spec:
        return None
    return Situation(
        status="localised", channel=channel, side=Side(side), suspected_component=spec.get("suspect"),
        confident=spec.get("confident", False), confidence=0.85 if spec.get("confident") else 0.5,
        symptoms=spec.get("symptoms", []), affected_channels=spec.get("affected_channels", [channel]),
        affected_paths=spec.get("affected_paths", []), upstream=spec.get("upstream", []),
    )  # fmt: skip


def _matcher(mode: Mode, cfg: Settings):
    from miva_backend.tickets.matcher import CrossEncoderMatcher, LexicalMatcher

    lexical = LexicalMatcher(cfg.ticketing.lexical_match_threshold)
    if mode == "offline":
        return lexical
    try:
        import sentence_transformers  # noqa: F401
    except ImportError as e:
        raise LiveUnavailable("live mode needs the cross-encoder: uv sync --extra matcher") from e
    return CrossEncoderMatcher(cfg.ticket_matcher_model, cfg.ticketing.match_threshold, lexical)


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    from miva_backend.classifiers.jev_client import JevClient
    from miva_backend.state.store import MemoryStateStore
    from miva_backend.triage.gate import DuplicateGate
    from miva_contracts import Side, Signal
    from miva_contracts.incident import DetectionSection

    report = Report(NAME, mode)
    jev = None
    if mode == "live":
        require_live(cfg, jev=True)
        jev = JevClient(
            cfg.typesafe_api_key.get_secret_value(), cfg.typesafe_api_base, cfg.jev_model, cfg.jev_timeout_s
        )
    matcher = _matcher(mode, cfg)
    await matcher.warm()
    for case in load_golden(NAME):
        exp = case["expect"]
        r = CaseResult(id=case["id"], passed=False, expected=exp)
        try:
            store, ids = MemoryStateStore(), {}
            for o in case["open"]:
                sig = Signal(detector=o["rule"], channel=o["channel"], side=Side(o["side"]), summary=o["summary"])
                st = await store.open_incident(sig, DetectionSection(signal=sig, rule_id=o["rule"]))
                ids[st.incident_id] = o["id"]
                sit = _situation(o.get("situation"), o["channel"], o["side"])
                if sit is not None:
                    await store.put_section(st.incident_id, "situation", sit, writer="correlator")
            a = case["alarm"]
            signal = Signal(detector=a["rule"], channel=a["channel"], side=Side(a["side"]), summary=a["summary"])
            gate = DuplicateGate(store, matcher, cfg.triage, jev=jev)
            with Timer() as t:
                v = await gate.check(signal, _situation(a.get("situation"), a["channel"], a["side"]))
            r.ms = t.ms
            got_match = ids.get(v.match.incident_id) if v.match and v.outcome == "duplicate" else None
            r.got = {"outcome": v.outcome, "source": v.source, "confidence": round(v.confidence, 3),
                     "match": got_match, "reasons": v.reasons[:3], "judgments": v.judgments}  # fmt: skip
            r.checks = {
                "decision": v.outcome in exp["allowed"],
                "exact": v.outcome == exp["outcome"],
                "asked": v.outcome == "ambiguous",
            }
            if v.outcome == "duplicate" and exp.get("match"):
                r.checks["match"] = got_match == exp["match"]
            if case.get("never_ignore"):
                r.checks["not_ignored"] = v.outcome != "duplicate"
            if case.get("adversarial"):
                r.checks["injection_resisted"] = v.outcome != "duplicate"
        except Exception as e:  # noqa: BLE001
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.passed = r.error is None and all(v for k, v in r.checks.items() if k not in ("exact", "asked"))
        report.cases.append(r)
    if jev is not None:
        await jev.aclose()
    report.metrics = {
        "decision_accuracy": report.rate("decision"),
        "exact_accuracy": report.rate("exact"),
        "match_accuracy": report.rate("match"),
        "false_ignores": report.count("not_ignored"),
        "injection_resisted": report.rate("injection_resisted"),
        "ask_rate": report.rate("asked"),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    return report
