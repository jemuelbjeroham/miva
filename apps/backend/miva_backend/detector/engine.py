"""Rule-based anomaly detector: window in, `Signal`s out. Deterministic and cheap, so it can see every log line.

- `ingest(event)`: add to the window and check the event-driven rules for that channel.
- `tick()`: check heartbeat (absence) rules for every channel the window has seen.
- One Signal per (rule, channel) per cooldown. The controller merges repeats into the open incident.
- `dry_run(...)`: replay the window through a proposed rule (rule changes from chat / voice).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from miva_contracts import LogEvent, Side, Signal
from miva_contracts.incident import AbsenceRule, DetectionRule, DryRunResult, RuleSet
from miva_observability import get_logger

from ..ingest.window import EventWindow, utcnow
from .rules import Match, evaluate, evaluate_absence, render_summary

log = get_logger(__name__)


class DetectorEngine:
    def __init__(self, rules: RuleSet, window: EventWindow, clock: Callable[[], datetime] = utcnow) -> None:
        self.window, self.clock = window, clock
        self._rules = rules
        self._fired: dict[tuple[str, str | None], datetime] = {}

    @property
    def rules(self) -> RuleSet:
        return self._rules

    def replace_rules(self, rules: RuleSet) -> None:
        log.info("detector rules replaced", extra={"version": rules.version, "rules": len(rules.rules)})
        self._rules = rules

    # ------------------------------------------------------------------ live
    def ingest(self, event: LogEvent) -> list[Signal]:
        self.window.add(event)
        events = self.window.events(event.channel)
        now = self.clock()
        out = []
        for rule in self._rules.rules:
            if isinstance(rule, AbsenceRule):
                continue
            m = evaluate(rule, events, now)
            if m and (s := self._emit(rule, event.channel, m, events, now)):
                out.append(s)
        return out

    def tick(self) -> list[Signal]:
        now = self.clock()
        out = []
        for rule in self._rules.rules:
            if not isinstance(rule, AbsenceRule):
                continue
            for channel in self.window.channels():
                last = {s: self.window.last_events(s, channel) for s in rule.systems}
                m = evaluate_absence(rule, last, now)
                if m and (s := self._emit(rule, channel, m, self.window.events(channel), now)):
                    out.append(s)
        return out

    def _emit(
        self, rule: DetectionRule, channel: str | None, m: Match, events: list[LogEvent], now: datetime
    ) -> Signal | None:
        key = (rule.id, channel)
        last = self._fired.get(key)
        if last is not None and (now - last).total_seconds() < rule.cooldown_s:
            return None
        self._fired[key] = now
        sig = Signal(
            detector=rule.id,
            channel=channel,
            summary=render_summary(rule, channel, m),
            evidence=m.evidence,
            side=m.latest.side if m.latest else None,
            fault_domain=rule.fault_domain,
            min_severity=rule.min_severity,
            rule_version=self._rules.version,
            facts=self._facts(rule, m, events, now),
        )
        log.info("signal", extra={"detector": rule.id, "channel": channel, "signal_id": sig.id})
        return sig

    @staticmethod
    def _facts(rule: DetectionRule, m: Match, events: list[LogEvent], now: datetime) -> dict:
        """What code already knows, stated plainly for the classifier (so the model doesn't re-derive it)."""
        e = m.latest
        side = e.side if e else None
        facts: dict = {
            "rule_kind": rule.kind,
            "rule_description": rule.description,
            "matching_events": len(m.evidence),
            "observed_for_s": round((now - m.first_ts).total_seconds()) if m.first_ts else 0,
        }
        if e is not None and "on_air" in e.attrs:
            facts["on_air"] = bool(e.attrs["on_air"])
        if side is not None:
            other = Side.B if side == Side.A else Side.A
            peers = [x for x in events if x.side == other and x.system == e.system]
            if peers:
                p = peers[-1]
                facts["other_side"] = other.value
                facts["other_side_status"] = p.attrs.get("health") or ("error" if p.level == "ERROR" else "ok")
                if "on_air" in p.attrs:
                    facts["other_side_on_air"] = bool(p.attrs["on_air"])
        return facts

    # ------------------------------------------------------------------ dry run
    def dry_run(self, rule: DetectionRule, current: DetectionRule | None = None) -> DryRunResult:
        """How often `rule` (and the current version of it) would have fired over the window, with cooldowns."""
        events = self.window.all_events()

        def fires(r: DetectionRule | None) -> int:
            if r is None or not r.enabled:
                return 0
            seen: dict[str | None, list[LogEvent]] = {}
            last_fire: dict[str | None, datetime] = {}
            count = 0
            for ev in events:
                seen.setdefault(ev.channel, []).append(ev)
                if isinstance(r, AbsenceRule):
                    continue  # heartbeat rules need wall-clock ticks; replay counts only event-driven rules
                if evaluate(r, seen[ev.channel], ev.ts):
                    prev = last_fire.get(ev.channel)
                    if prev is None or (ev.ts - prev).total_seconds() >= r.cooldown_s:
                        last_fire[ev.channel] = ev.ts
                        count += 1
            return count

        return DryRunResult(
            replayed_events=len(events),
            window_s=self.window.window.total_seconds(),
            fires_before=fires(current),
            fires_after=fires(rule),
        )
