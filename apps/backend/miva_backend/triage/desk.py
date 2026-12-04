"""Triage desk: what happens to an alarm MIVA's detector raises, before any incident work starts.

    the same rule on the same channel is already open        -> attach silently (the alarm is repeating)
    an "ask the SRE" notice is open for this alarm             -> fold the repeat into that notice
    otherwise T1 (no model) + the duplicate check (gate.py):
        duplicate  -> attach to the open incident as evidence; console notice "ignored" with [Raise ticket]
        new        -> open the incident (full flow) + raise its ticket; console notice "opened"
        ambiguous  -> console notice "ambiguous" [Same as INC-x] [New issue]; nothing opened yet. If nobody answers by
                      `default_at` (the watcher sweeps): on air / SEV1-2 -> open it provisionally (no second
                      bridge until confirmed) ; otherwise -> attach to the open incident.
SRE decisions (POST /sre/triage/{id}; who decided comes from the session, never the page):
    ignored   + raise_ticket -> open the incident from the stored alarm, raise its ticket (an override: logged)
    ambiguous + same / new   -> attach / open (+ ticket)
    opened (provisional) + new -> confirmed: start the bridge if severity policy wants one
    opened (provisional) + same -> close it as a duplicate of the match and attach its alarm there
    any + dismiss            -> resolved
Dismiss all (POST /sre/triage/dismiss-all): every open notice settled the way MIVA decided it: an ambiguous one takes
its default answer, any other is dismissed (what MIVA did stands).
Revert (POST /sre/triage/{id}/revert), once per notice:
    dismissed                -> open again, with its buttons (nothing had happened)
    ambiguous, same          -> open the alarm as a new incident (+ ticket)
    ambiguous, new           -> merge the incident it opened back into the match
    anything else            -> not here: the console offers to ask MIVA
One decision at a time under the controller's lock, so two alarms never open two incidents for one fault.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from miva_config.config import TriageSettings
from miva_contracts import Severity, Signal
from miva_contracts.console import TriageAction, TriageNotice
from miva_contracts.incident import Situation
from miva_observability import bind_context, get_logger

from ..correlator.engine import Correlator
from ..orchestrator.controller import IncidentController, SignalOutcome
from ..tickets.desk import TicketDesk
from .gate import DuplicateGate, Verdict
from .notices import Notices, new_id

log = get_logger(__name__)
DEFAULT_BY = "miva:default"


class TriageError(ValueError):
    """The decision does not apply (unknown notice, already resolved, or not one of its buttons)."""


def high_stakes(signal: Signal) -> bool:
    """On air now, or a SEV1-2 floor: an unanswered question must not leave a real outage without an incident."""
    return bool(signal.facts.get("on_air")) or signal.min_severity in (Severity.SEV1, Severity.SEV2)


def accept_action(n: TriageNotice) -> TriageAction | None:
    """What "Dismiss all" does with an open notice: keep MIVA's decision."""
    if n.kind == "ambiguous":
        return n.default_action if n.default_action in n.actions else None
    return "dismiss" if "dismiss" in n.actions else None


def revertible(n: TriageNotice) -> bool:
    if n.status != "resolved" or n.reverted_by:
        return False
    if n.decision == "dismiss":
        return True
    if n.kind == "ambiguous" and n.match is not None:
        return n.decision == "same" or (n.decision == "new" and n.incident_id is not None)
    return False


class TriageDesk:
    def __init__(
        self,
        controller: IncidentController,
        gate: DuplicateGate,
        notices: Notices,
        cfg: TriageSettings,
        *,
        tickets: TicketDesk | None = None,
        correlator: Correlator | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.controller, self.gate, self.notices, self.cfg = controller, gate, notices, cfg
        self.tickets, self.correlator, self.clock = tickets, correlator, clock
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ alarms
    async def handle(self, signal: Signal) -> SignalOutcome:
        c = self.controller
        async with c.lock:
            exact = await c.store.find_open(signal.detector, signal.channel)
            if exact:
                await c.attach(exact, signal)
                return SignalOutcome(exact, merged=True)
            asked = await self._open_notice("ambiguous", signal.detector, signal.channel)
            if asked is not None:
                asked.count += 1
                asked.updated_at = self.clock()
                await self.notices.save(asked)
                return SignalOutcome(None, merged=False, notice_id=asked.id)
            sit: Situation | None = None
            if self.correlator is not None:
                try:
                    sit = await self.correlator.situate(signal, None, record=False)
                except Exception:  # noqa: BLE001 - the gate still works on text alone
                    log.warning("T1 failed before the duplicate check", exc_info=True)
            v = await self.gate.check(signal, sit)
            if v.outcome == "duplicate" and v.match is not None:
                await c.attach(v.match.incident_id, signal)
                n = await self._ignored(signal, v)
                return SignalOutcome(v.match.incident_id, merged=True, notice_id=n.id)
            if v.outcome == "new":
                iid = await c.open_new(signal)
            else:
                n = await self._ask(signal, v)
                return SignalOutcome(None, merged=False, notice_id=n.id)
        n = await self._opened(signal, iid, v)
        return SignalOutcome(iid, merged=False, notice_id=n.id)

    async def _open_notice(self, kind: str, detector: str, channel: str | None) -> TriageNotice | None:
        for n in await self.notices.store.recent(self.cfg.keep_notices):
            if n.kind == kind and n.status == "open" and n.detector == detector and n.channel == channel:
                return n
        return None

    def _notice(self, kind, signal: Signal, v: Verdict | None, **kw) -> TriageNotice:
        now = self.clock()
        return TriageNotice(
            id=new_id(), kind=kind, status="open", created_at=now, updated_at=now, detector=signal.detector,
            channel=signal.channel, side=signal.side.value if signal.side else None, severity=signal.min_severity,
            summary=signal.summary[:300], match=v.match if v else None, candidates=v.candidates[:5] if v else [],
            confidence=v.confidence if v else None, reasons=(v.reasons if v else [])[:8], **kw,
        )  # fmt: skip

    async def _ignored(self, signal: Signal, v: Verdict) -> TriageNotice:
        assert v.match is not None
        now = self.clock()
        for n in await self.notices.store.recent(self.cfg.keep_notices):  # fold a storm into one notice
            if (
                n.kind == "ignored"
                and n.status == "open"
                and n.match
                and n.match.incident_id == v.match.incident_id
                and n.detector == signal.detector
                and now - n.updated_at <= timedelta(seconds=self.cfg.fold_s)
            ):
                n.count += 1
                n.updated_at = now
                return await self.notices.save(n)
        await self.controller.store.add_timeline(
            v.match.incident_id, "triage", f"alarm {signal.detector} attached as a duplicate ({v.source}, "
            f"{v.confidence:.2f})",
        )  # fmt: skip
        n = self._notice("ignored", signal, v, incident_id=v.match.incident_id, ticket_id=v.match.ticket_id,
                         actions=["raise_ticket", "dismiss"])  # fmt: skip
        return await self.notices.save(n, signal)

    async def _ask(self, signal: Signal, v: Verdict) -> TriageNotice:
        high = high_stakes(signal)
        wait = self.cfg.ask_default_high_s if high else self.cfg.ask_default_low_s
        n = self._notice(
            "ambiguous", signal, v, actions=["same", "new"], default_action="new" if high else "same",
            default_at=self.clock() + timedelta(seconds=wait),
        )  # fmt: skip
        return await self.notices.save(n, signal)

    async def _opened(self, signal: Signal, incident_id: str, v: Verdict | None, *, provisional: bool = False,
                      reasons: list[str] | None = None, force_ticket: bool = False) -> TriageNotice:  # fmt: skip
        n = self._notice(
            "opened", signal, v, incident_id=incident_id,
            actions=["new", "same", "dismiss"] if provisional and v and v.match else ["dismiss"],
        )  # fmt: skip
        if reasons:
            n.reasons = [*reasons, *n.reasons][:8]
        n.outcome = f"opened {incident_id}" + (" provisionally (no bridge until confirmed)" if provisional else "")
        await self.notices.save(n, signal)
        self._raise_ticket(incident_id, n.id, force_new=force_ticket)
        return n

    def _raise_ticket(self, incident_id: str, notice_id: str, *, force_new: bool = False) -> None:
        if self.tickets is None:
            return
        tickets = self.tickets

        async def work() -> None:
            with bind_context(incident_id=incident_id):
                deadline = self.clock() + timedelta(seconds=self.cfg.severity_wait_s)
                while self.clock() < deadline:  # the ticket's priority comes from the severity
                    st = await self.controller.store.get(incident_id)
                    if st is None or st.severity is not None:
                        break
                    await asyncio.sleep(0.25)
                try:
                    section = await tickets.raise_for(incident_id, force_new=force_new)
                    note, tid = (
                        f"ticket {section.ticket_id}" + (" (reused)" if section.reused else ""),
                        section.ticket_id,
                    )
                except Exception as e:  # noqa: BLE001 - the incident goes on; the notice says so
                    log.warning("ticket for a new incident failed", extra={"error": repr(e)[:200]})
                    note, tid = "the ticket could not be raised (see logs)", None
                n = await self.notices.store.get(notice_id)
                if n is not None:
                    n.ticket_id, n.outcome, n.updated_at = tid, f"{n.outcome or ''}; {note}".strip("; "), self.clock()
                    await self.notices.save(n)

        task = asyncio.create_task(work(), name=f"ticket-{incident_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------------ decisions
    async def decide(self, notice_id: str, action: TriageAction, by: str) -> TriageNotice:
        n = await self.notices.store.get(notice_id)
        if n is None:
            raise TriageError("no such notice")
        if n.status != "open":
            raise TriageError("this notice is already resolved")
        if action not in n.actions:
            raise TriageError(f"'{action}' is not an option on this notice")
        signal = await self.notices.store.signal(notice_id)
        c = self.controller
        outcome = "dismissed"
        if action != "dismiss" and signal is None and n.kind in ("ignored", "ambiguous"):
            raise TriageError("the alarm behind this notice is no longer stored")
        if n.kind == "ignored" and action == "raise_ticket":
            assert signal is not None
            async with c.lock:
                iid = await c.open_new(signal)
            if n.match is not None:
                await c.store.add_timeline(n.match.incident_id, "triage", f"{by} split alarm {n.detector} into {iid}")
            log.warning("duplicate decision overridden by a person",
                        extra={"notice_id": n.id, "match": n.match.incident_id if n.match else None, "by": by,
                               "confidence": n.confidence})  # fmt: skip
            await self._opened(signal, iid, None, reasons=[f"{by} said it is not a duplicate"], force_ticket=True)
            outcome = f"opened {iid}"
        elif n.kind == "ambiguous" and action == "same" and n.match is not None:
            assert signal is not None
            async with c.lock:
                await c.attach(n.match.incident_id, signal)
            outcome = f"attached to {n.match.incident_id}"
        elif n.kind == "ambiguous" and action == "new":
            assert signal is not None
            provisional = by == DEFAULT_BY
            async with c.lock:
                iid = await c.open_new(signal, hold_bridge=provisional)
            v = Verdict("ambiguous", n.confidence or 0.0, "rules", n.match, n.candidates, n.reasons)
            await self._opened(signal, iid, v, provisional=provisional,
                               reasons=["nobody answered in time: opened provisionally"] if provisional else
                               [f"{by} said it is a new issue"])  # fmt: skip
            outcome = f"opened {iid}" + (" provisionally" if provisional else "")
            n.incident_id = iid
        elif n.kind == "opened" and action == "new" and n.incident_id:
            outcome = await self._confirm(n.incident_id, by)
        elif n.kind == "opened" and action == "same" and n.incident_id and n.match is not None:
            await c.merge_into(n.incident_id, n.match.incident_id, by)
            if signal is not None:
                async with c.lock:
                    await c.attach(n.match.incident_id, signal)
            outcome = f"merged {n.incident_id} into {n.match.incident_id}"
        n.status, n.decision, n.decided_by, n.decided_at = "resolved", action, by, self.clock()
        n.outcome, n.updated_at = outcome, self.clock()
        await self.notices.save(n)
        log.info("triage decided", extra={"notice_id": n.id, "kind": n.kind, "action": action, "by": by,
                                           "outcome": outcome})  # fmt: skip
        return n

    async def dismiss_all(self, by: str) -> tuple[list[TriageNotice], list[str]]:
        """Settle every open notice the way MIVA decided it (see the module doc)."""
        decided, skipped = [], []
        for n in await self.notices.store.recent(self.cfg.keep_notices):
            if n.status != "open":
                continue
            action = accept_action(n)
            if action is None:
                skipped.append(n.id)
                continue
            try:
                decided.append(await self.decide(n.id, action, by))
            except TriageError as e:
                log.warning("dismiss all: notice skipped", extra={"notice_id": n.id, "error": str(e)})
                skipped.append(n.id)
        log.info("dismiss all", extra={"by": by, "decided": len(decided), "skipped": len(skipped)})
        return decided, skipped

    async def revert(self, notice_id: str, by: str) -> TriageNotice:
        n = await self.notices.store.get(notice_id)
        if n is None:
            raise TriageError("no such notice")
        if not revertible(n):
            raise TriageError("this decision can't be undone here; ask MIVA to look at it")
        c = self.controller
        if n.decision == "dismiss":
            n.status, n.decision, n.decided_by, n.decided_at, n.outcome = "open", None, None, None, None
            n.default_at = None  # a person is looking at it again: no automatic answer
            outcome = "opened again"
        elif n.decision == "same":
            signal = await self.notices.store.signal(notice_id)
            if signal is None:
                raise TriageError("the alarm behind this notice is no longer stored")
            async with c.lock:
                iid = await c.open_new(signal)
            assert n.match is not None
            await c.store.add_timeline(n.match.incident_id, "triage", f"{by} split alarm {n.detector} into {iid}")
            await self._opened(signal, iid, None, reasons=[f"{by} reverted 'same issue': a new issue"],
                               force_ticket=True)  # fmt: skip
            n.decision, n.incident_id = "new", iid
            outcome = f"reverted to a new issue: opened {iid}"
        else:  # ambiguous, new: merge back
            assert n.match is not None and n.incident_id is not None
            await c.merge_into(n.incident_id, n.match.incident_id, by)
            signal = await self.notices.store.signal(notice_id)
            if signal is not None:
                async with c.lock:
                    await c.attach(n.match.incident_id, signal)
            outcome = f"reverted to the same issue: merged {n.incident_id} into {n.match.incident_id}"
            n.decision = "same"
        n.reverted_by, n.updated_at = by, self.clock()
        if n.status == "resolved":
            n.outcome = outcome
        await self.notices.save(n)
        log.warning("triage decision reverted", extra={"notice_id": n.id, "kind": n.kind, "by": by,
                                                        "outcome": outcome})  # fmt: skip
        return n

    async def _confirm(self, incident_id: str, by: str) -> str:
        """A provisional incident confirmed as new: the bridge and the on-call phone call it held back, if its
        severity wants them."""
        c = self.controller
        st = await c.store.get(incident_id)
        await c.store.add_timeline(incident_id, "triage", f"confirmed as a new issue by {by}")
        started = []
        actions = c.policy.actions(st.severity.label) if st and st.severity else None
        if st and actions and actions.bridge and st.bridge is None:
            c.start_bridge(incident_id, requested_by=by)
            started.append("bridge")
        if (
            st
            and actions
            and actions.page
            and "caller_agent" not in st.agents
            and c.start_call(incident_id, requested_by=by)
        ):
            started.append("on-call call")
        return f"confirmed {incident_id}" + (f"; {' and '.join(started)} starting" if started else "")

    async def apply_defaults(self) -> int:
        """Ambiguous notices nobody answered in time get their default (the watcher calls this every pass)."""
        now, done = self.clock(), 0
        for n in await self.notices.store.recent(self.cfg.keep_notices):
            if (
                n.kind == "ambiguous"
                and n.status == "open"
                and n.default_at
                and n.default_at <= now
                and n.default_action
            ):
                try:
                    await self.decide(n.id, n.default_action, DEFAULT_BY)
                    done += 1
                except TriageError as e:
                    log.warning("triage default not applied", extra={"notice_id": n.id, "error": str(e)})
        return done

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
