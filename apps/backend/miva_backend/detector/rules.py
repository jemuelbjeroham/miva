"""The five rule evaluators. Rules are data (`policies/detection_rules.yaml`, `miva_contracts.incident`); this
module is the only code that interprets them. Pure functions over a list of events: no I/O, no LLM.
"""

from __future__ import annotations

import operator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from miva_contracts import LogEvent
from miva_contracts.incident import (
    AbsenceRule,
    DetectionRule,
    DisagreementRule,
    MatchRule,
    RateRule,
    RuleSet,
    ThresholdRule,
)

_OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le, "==": operator.eq, "!=": operator.ne}


def load_rules(path: Path) -> RuleSet:
    return RuleSet.model_validate(yaml.safe_load(path.read_text()))


@dataclass
class Match:
    """A rule fired: the events that made it fire, newest last."""

    rule: DetectionRule
    evidence: list[LogEvent]
    value: Any = None
    first_ts: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def latest(self) -> LogEvent | None:
        return self.evidence[-1] if self.evidence else None


def _scope(rule: DetectionRule, events: list[LogEvent], now: datetime) -> list[LogEvent]:
    cutoff = now - timedelta(seconds=rule.window_s)
    return [e for e in events if e.ts >= cutoff and (not rule.systems or e.system in rule.systems)]


def _has(e: LogEvent, attrs: dict[str, Any]) -> bool:
    return all(e.attrs.get(k) == v for k, v in attrs.items())


def _compare(actual: Any, op: str, expected: Any) -> bool:
    if actual is None:
        return False
    try:
        if isinstance(expected, bool) or isinstance(actual, bool):
            return _OPS[op](bool(actual), bool(expected)) if op in ("==", "!=") else False
        if isinstance(expected, int | float):
            return _OPS[op](float(actual), float(expected))
        return _OPS[op](str(actual), str(expected))
    except (TypeError, ValueError):
        return False


def _counted(rule: DetectionRule, hits: list[LogEvent], min_count: int, value: Any = None) -> Match | None:
    if len(hits) < min_count:
        return None
    return Match(rule=rule, evidence=hits[-5:], value=value, first_ts=hits[0].ts)


def _threshold(rule: ThresholdRule, events: list[LogEvent], now: datetime) -> Match | None:
    hits = [e for e in _scope(rule, events, now) if _compare(e.attrs.get(rule.attr), rule.op, rule.value)]
    return _counted(rule, hits, rule.min_count, hits[-1].attrs.get(rule.attr) if hits else None)


def _match(rule: MatchRule, events: list[LogEvent], now: datetime) -> Match | None:
    hits = [
        e
        for e in _scope(rule, events, now)
        if _has(e, rule.attrs) and (rule.level is None or e.level.upper() == rule.level.upper())
    ]
    return _counted(rule, hits, rule.min_count)


def _rate(rule: RateRule, events: list[LogEvent], now: datetime) -> Match | None:
    hits = [e for e in _scope(rule, events, now) if e.level.upper() == rule.level.upper()]
    m = _counted(rule, hits, rule.min_count, len(hits))
    if m:
        m.extra["system"] = max({e.system for e in hits}, key=lambda s: sum(e.system == s for e in hits))
    return m


def _disagreement(rule: DisagreementRule, events: list[LogEvent], now: datetime) -> Match | None:
    scoped = [e for e in events if e.ts >= now - timedelta(seconds=rule.window_s)]
    claims = [e for e in scoped if e.system == rule.claim_system and _has(e, rule.claim)]
    # A claim is contradicted when the other system's LATEST report on the same side, as of that claim, says
    # healthy: a stale "ok" from before an outage is not a contradiction, and side B's healthy playout says
    # nothing about side A's probe. Fires once `min_count` claims in the window are contradicted.
    contradicted: list[tuple[LogEvent, LogEvent]] = []
    for c in claims:
        peers = [
            e
            for e in scoped
            if e.system == rule.contradiction_system
            and e.ts <= c.ts
            and (c.side is None or e.side is None or e.side == c.side)
        ]
        if peers and _has(peers[-1], rule.contradiction):
            contradicted.append((c, peers[-1]))
    if len(contradicted) < rule.min_count:
        return None
    c, peer = contradicted[-1]
    return Match(rule=rule, evidence=[c, peer], value=len(contradicted), first_ts=contradicted[0][0].ts)


def evaluate(rule: DetectionRule, events: list[LogEvent], now: datetime) -> Match | None:
    """Event-driven rules over one channel's window. Absence rules are evaluated by `evaluate_absence`."""
    if not rule.enabled:
        return None
    match rule:
        case ThresholdRule():
            return _threshold(rule, events, now)
        case MatchRule():
            return _match(rule, events, now)
        case RateRule():
            return _rate(rule, events, now)
        case DisagreementRule():
            return _disagreement(rule, events, now)
    return None


def evaluate_absence(rule: AbsenceRule, last_seen: dict[str, list[LogEvent]], now: datetime) -> Match | None:
    """`last_seen`: system -> its last event on this channel, one per side. Never seen = no alarm.
    One silent side is enough: side B still reporting does not hide side A going quiet."""
    if not rule.enabled:
        return None
    for system in rule.systems:
        for last in sorted(last_seen.get(system, []), key=lambda e: e.ts):
            if (now - last.ts).total_seconds() >= rule.silence_s:
                return Match(rule=rule, evidence=[last], value=round((now - last.ts).total_seconds()), first_ts=last.ts)
    return None


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return "?"


def render_summary(rule: DetectionRule, channel: str | None, m: Match) -> str:
    """Fill the rule's summary template. Values come from log fields: the result is UNTRUSTED text."""
    e = m.latest
    fields = _SafeDict(
        channel=channel or "global",
        side=(e.side.value if e and e.side else "?"),
        system=m.extra.get("system") or (e.system if e else "?"),
        value=m.value if m.value is not None else "?",
    )
    return rule.summary.format_map(fields)[:200]
