"""The duplicate check: is an alarm MIVA detected a NEW issue, or one already open? (`DuplicateGate.check`)

Decided in layers, cheapest and surest first; code takes every decision:
1. scope (code): open incidents on the alarm's channel, or whose T1 blast radius covers it, or whose suspect sits
   upstream / downstream of the alarm's suspect. A different side of the same channel is out of scope unless the
   incident hits both paths or T1 says the channel's backup is degraded (the other side IS that backup). An
   incident whose ticket is closed in the ticket system is not a candidate.
2. same component (code): T1 confidently points both at the same suspect -> duplicate (0.95).
   redundant pair (code): the other side of a channel whose backup T1 calls degraded -> duplicate (0.9): one
   outage of the channel, both of its paths (e.g. both playout pods down), never a second incident and bridge.
3. cross-encoder (local, no network): the alarm vs each candidate's summary. >= `duplicate_at` -> duplicate;
   <= `new_below` (for every candidate) -> new.
4. Jev, only in the band in between (two atomic judgments, triage/questions.py) -> duplicate / new / unsettled.
5. still unsettled (or Jev not configured / failed) -> ambiguous: the SRE decides on the console.
Alarm and incident texts are UNTRUSTED: they are compared and judged, never obeyed.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Literal

from miva_config.config import TriageSettings
from miva_contracts import IncidentStatus, Signal
from miva_contracts.console import TriageMatch
from miva_contracts.incident import IncidentState, Situation
from miva_observability import get_logger

from ..classifiers.jev_client import JevClient
from ..state.store import StateStore
from ..tickets.gateway import TicketGateway
from ..tickets.matcher import IssueMatcher
from .questions import QUESTIONS, VERSION, build_state, decide

log = get_logger(__name__)
Outcome = Literal["duplicate", "new", "ambiguous"]


@dataclass
class Verdict:
    outcome: Outcome
    confidence: float
    source: str  # same_component | cross_encoder | jev | rules
    match: TriageMatch | None = None
    candidates: list[TriageMatch] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    judgments: dict[str, float] = field(default_factory=dict)


def alarm_text(signal: Signal, sit: Situation | None) -> str:
    extra = []
    if sit is not None and sit.symptoms:
        extra.append("symptoms: " + ", ".join(sit.symptoms))
    if sit is not None and sit.suspected_component:
        extra.append(f"at {sit.suspected_component}")
    return " ".join([signal.summary, *extra])


def incident_text(st: IncidentState) -> str:
    sit, extra = st.situation, []
    if sit is not None and sit.symptoms:
        extra.append("symptoms: " + ", ".join(sit.symptoms))
    if sit is not None and sit.suspected_component:
        extra.append(f"at {sit.suspected_component}")
    return " ".join([st.summary, *extra])


def _side(st: IncidentState) -> str | None:
    if st.situation and st.situation.side:
        return str(getattr(st.situation.side, "value", st.situation.side))
    det = st.detection
    return det.signal.side.value if det and det.signal.side else None


def pair_down(st: IncidentState, signal: Signal, sit: Situation | None) -> bool:
    """The alarm is the other side of the incident's channel, and T1 (for either) says the backup is degraded: the
    channel's two paths failing together are one outage."""
    side, theirs = (signal.side.value if signal.side else None), _side(st)
    if signal.channel != st.channel or not side or not theirs or side == theirs:
        return False
    both = bool(st.situation and len(st.situation.affected_paths) > 1)
    return both or any(x is not None and x.redundancy == "backup_degraded" for x in (st.situation, sit))


def in_scope(st: IncidentState, signal: Signal, sit: Situation | None) -> tuple[bool, str]:
    """Could this open incident be the alarm's fault at all? (code; topology-aware through T1)"""
    isit = st.situation
    affected = set(isit.affected_channels) if isit else set()
    near = False
    if sit is not None and isit is not None and sit.suspected_component and isit.suspected_component:
        near = sit.suspected_component == isit.suspected_component or (
            sit.suspected_component in isit.upstream or isit.suspected_component in sit.upstream
        )
    if signal.channel != st.channel and signal.channel not in affected and not near:
        return False, "another channel, outside its blast radius"
    side, theirs = (signal.side.value if signal.side else None), _side(st)
    both_paths = bool(isit and len(isit.affected_paths) > 1)
    if side and theirs and side != theirs and not both_paths and not near:
        if pair_down(st, signal, sit):
            return True, f"side {side}: the backup of the incident's side {theirs}, degraded"
        return False, f"side {side} vs the incident's side {theirs}"
    return True, "same channel" if signal.channel == st.channel else "in its blast radius"


def _match(st: IncidentState, score: float, source: str, reasons: list[str]) -> TriageMatch:
    return TriageMatch(
        incident_id=st.incident_id, ticket_id=st.ticket.ticket_id if st.ticket else None, channel=st.channel,
        severity=st.severity.label if st.severity else None, summary=st.summary[:300], score=round(score, 3),
        source=source, reasons=reasons,  # type: ignore[arg-type]
    )  # fmt: skip


class DuplicateGate:
    def __init__(
        self,
        store: StateStore,
        matcher: IssueMatcher,
        cfg: TriageSettings,
        *,
        jev: JevClient | None = None,
        tickets: TicketGateway | None = None,
    ) -> None:
        self.store, self.matcher, self.cfg, self.jev, self.tickets = store, matcher, cfg, jev, tickets

    async def _open_tickets(self, channel: str | None) -> set[str] | None:
        """Ticket ids open on the channel in the ticket system; None when it can't say (then tickets don't filter)."""
        if self.tickets is None or not channel:
            return None
        try:
            return {t.id for t in await self.tickets.open_on_channel("triage", channel)}
        except Exception as e:  # noqa: BLE001 - the ticket system is down: decide on the incidents alone
            log.warning("ticket status unavailable for the duplicate check", extra={"error": type(e).__name__})
            return None

    async def candidates(self, signal: Signal, sit: Situation | None) -> tuple[list[IncidentState], list[str]]:
        opened = [s for s in await self.store.list_recent(200) if s.status != IncidentStatus.CLOSED]
        notes: list[str] = []
        scoped = []
        for st in opened:
            ok, why = in_scope(st, signal, sit)
            if ok:
                scoped.append(st)
            elif st.channel == signal.channel:
                notes.append(f"{st.incident_id} not a match: {why}")
        open_ids = await self._open_tickets(signal.channel) if any(s.ticket for s in scoped) else None
        if open_ids is not None:
            kept = []
            for st in scoped:
                if st.ticket and st.channel == signal.channel and st.ticket.ticket_id not in open_ids:
                    notes.append(f"{st.incident_id} not a match: its ticket {st.ticket.ticket_id} is closed")
                else:
                    kept.append(st)
            scoped = kept
        return scoped, notes

    async def check(self, signal: Signal, sit: Situation | None) -> Verdict:
        t0 = time.perf_counter()
        scoped, notes = await self.candidates(signal, sit)
        v = await self._decide(signal, sit, scoped, notes)
        log.info(
            "duplicate check",
            extra={"outcome": v.outcome, "source": v.source, "confidence": v.confidence,
                   "match": v.match.incident_id if v.match else None, "candidates": len(scoped),
                   "detector": signal.detector, "channel": signal.channel, "judgments": v.judgments or None,
                   "ms": round((time.perf_counter() - t0) * 1000)},
        )  # fmt: skip
        return v

    async def _decide(self, signal: Signal, sit: Situation | None, scoped: list[IncidentState], notes: list[str]):
        if not scoped:
            return Verdict("new", 0.95, "rules", reasons=[*notes, "no open incident in scope"][:8])
        if sit is not None and sit.confident and sit.suspected_component:
            for st in scoped:
                isit = st.situation
                if isit and isit.confident and isit.suspected_component == sit.suspected_component:
                    why = [f"T1 points both at {sit.suspected_component}"]
                    m = _match(st, 0.95, "same_component", why)
                    return Verdict("duplicate", 0.95, "same_component", m, [m], why)
        for st in scoped:
            if pair_down(st, signal, sit):
                side = signal.side.value if signal.side else "?"
                why = [f"side {side} of {st.channel} is the degraded backup of {st.incident_id}: one outage"]
                m = _match(st, 0.9, "rules", why)
                return Verdict("duplicate", 0.9, "rules", m, [m], why)
        scores = await self.matcher.scores(alarm_text(signal, sit), [incident_text(s) for s in scoped])
        ranked = sorted(zip(scores, scoped, strict=True), key=lambda x: -x[0])
        cands = [_match(st, sc, "cross_encoder", []) for sc, st in ranked[:5]]
        best_score, best = ranked[0]
        if best_score >= self.cfg.duplicate_at:
            m = cands[0].model_copy(update={"reasons": [f"cross-encoder {best_score:.2f} >= {self.cfg.duplicate_at}"]})
            return Verdict("duplicate", best_score, "cross_encoder", m, cands, m.reasons)
        if best_score <= self.cfg.new_below:
            why = [*notes, f"best cross-encoder score {best_score:.2f} <= {self.cfg.new_below}"][:8]
            return Verdict("new", 1 - best_score, "cross_encoder", None, cands, why)
        if self.jev is not None:
            try:
                ans = await asyncio.wait_for(
                    self.jev.ask(build_state(signal, sit, best), QUESTIONS), self.cfg.jev_timeout_s
                )
                j = {q: ans.noul(q) for q in QUESTIONS}
            except Exception as e:  # noqa: BLE001 - Jev down: the SRE decides
                log.warning("duplicate check: Jev failed", extra={"error": repr(e)[:200], "q": VERSION})
                j = {}
            if j:
                decided = decide(j, self.cfg.jev_yes, self.cfg.jev_no)
                m = _match(best, j["same_problem"], "jev", [f"Jev: same problem {j['same_problem']:.2f}, new "
                                                            f"symptom {j['new_symptom']:.2f}"])  # fmt: skip
                if decided is not None:
                    outcome, row = decided
                    conf = j["same_problem"] if outcome == "duplicate" else 1 - j["same_problem"]
                    return Verdict(outcome, round(conf, 3), "jev", m if outcome == "duplicate" else None,  # type: ignore[arg-type]
                                   [m, *cands[1:]], [row, *m.reasons], j)  # fmt: skip
                return Verdict("ambiguous", round(j["same_problem"], 3), "jev", m, [m, *cands[1:]],
                               ["Jev could not settle it", *m.reasons], j)  # fmt: skip
        why = [f"cross-encoder {best_score:.2f}: between {self.cfg.new_below} and {self.cfg.duplicate_at}"]
        return Verdict("ambiguous", best_score, "cross_encoder", cands[0], cands, why)
