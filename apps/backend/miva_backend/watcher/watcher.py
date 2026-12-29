"""The incident watcher: always running, one leader, every open incident every `interval_s` until it is closed.

Each pass (no model; T1 observations and code):
- health of the incident's scope (its channel side(s), and the channels in T1's blast radius), from the latest
  component logs and probes -> healthy for `healthy_hold_s` -> MITIGATED (timeline, ticket comment, console notice);
  unhealthy again while mitigated -> RELAPSE: the status it had comes back, MIVA plans again (console notice).
- T1 again (look only): a changed localisation is written to the incident; an incident with findings only whose T1
  turns confident -> plan again (MIVA's act-or-findings gate still decides).
- approvals waiting longer than `approval_escalate_s` -> escalated once: the on-call is paged, console notice.
- the ticket, every `ticket_sync_s`: still open in the ticket system? Closed there -> noted, console notice.
- the duplicate check's unanswered questions past their deadline get their default (triage desk).
Everything it learns goes into the incident's `watch` section (and so the graph, the bridge's brief, the consoles'
context): the shared picture stays current between agents' runs.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from miva_config.config import WatcherSettings
from miva_contracts import IncidentStatus
from miva_contracts.console import TriageNotice
from miva_contracts.incident import IncidentState, WatchSection
from miva_contracts.operator import OnCallPageRequest
from miva_observability import bind_context, get_logger

from ..closing.desk import CloseDesk
from ..correlator.engine import Correlator
from ..operator.oncall import OnCallPager
from ..orchestrator.controller import IncidentController
from ..state.store import StateStore
from ..tickets.gateway import TicketGateway
from ..triage.desk import TriageDesk
from ..triage.notices import Notices, new_id
from .lock import LeaderLock, LocalLock

log = get_logger(__name__)
NAME = "watcher"
MAX_REPLANS = 2  # plans the watcher may ask for per incident (a relapse, findings -> confident)


class IncidentWatcher:
    def __init__(
        self,
        store: StateStore,
        cfg: WatcherSettings,
        *,
        controller: IncidentController,
        correlator: Correlator | None,
        notices: Notices,
        triage: TriageDesk | None = None,
        tickets: TicketGateway | None = None,
        pager: OnCallPager | None = None,
        lock: LeaderLock | None = None,
        closing: CloseDesk | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.store, self.cfg, self.controller, self.correlator = store, cfg, controller, correlator
        self.notices, self.triage, self.tickets, self.pager = notices, triage, tickets, pager
        self.lock, self.clock, self.closing = lock or LocalLock(), clock, closing
        self.passes = 0

    async def run(self) -> None:
        log.info("incident watcher started", extra={"interval_s": self.cfg.interval_s})
        try:
            while True:
                if await self.lock.acquire():
                    try:
                        await self.tick()
                    except Exception:  # noqa: BLE001 - one bad pass must not stop the watcher
                        log.exception("watcher pass failed")
                await asyncio.sleep(self.cfg.interval_s)
        finally:
            await self.lock.release()

    async def tick(self) -> dict[str, int]:
        t0 = time.perf_counter()
        self.passes += 1
        defaults = await self.triage.apply_defaults() if self.triage is not None else 0
        opened = [s for s in await self.store.list_recent(200) if s.status != IncidentStatus.CLOSED]
        counts = {"incidents": len(opened), "defaults": defaults, "changed": 0}
        for st in opened:
            with bind_context(incident_id=st.incident_id):
                try:
                    if await self.check(st):
                        counts["changed"] += 1
                except Exception:  # noqa: BLE001
                    log.exception("watcher check failed")
        log.debug("watcher pass", extra={**counts, "ms": round((time.perf_counter() - t0) * 1000)})
        return counts

    # ------------------------------------------------------------------ one incident
    def _scope(self, st: IncidentState) -> list[tuple[str, str | None]]:
        sit, det = st.situation, st.detection
        side = None
        if sit and sit.side:
            side = str(getattr(sit.side, "value", sit.side))
        elif det and det.signal.side:
            side = det.signal.side.value
        pairs = [(st.channel, side)] if st.channel else []
        for ch in sit.affected_channels if sit else []:
            if ch != st.channel:
                pairs.append((ch, None))
        return pairs

    def health(self, st: IncidentState) -> str:
        if self.correlator is None:
            return "unknown"
        seen = []
        for ch, side in self._scope(st):
            sides = [side] if side else (self.correlator.topology.sides(ch) or ["A", "B"])
            for s in sides:
                ob = self.correlator.observe(ch, s)
                if ob.any_logs:
                    seen.append(ob.healthy)
        if not seen:
            return "unknown"
        return "healthy" if all(seen) else "unhealthy"

    async def check(self, st: IncidentState) -> bool:
        """One look at one incident. True when something changed (and was written)."""
        now, iid = self.clock(), st.incident_id
        w = (st.watch or WatchSection()).model_copy(deep=True)
        before = w.model_dump(exclude={"checked_at", "checks"})
        w.checks += 1
        w.checked_at = now
        health = self.health(st)
        if health == "healthy":
            if w.health != "healthy" or w.healthy_since is None:
                w.healthy_since, w.unhealthy_since = now, None
            held = now - w.healthy_since >= timedelta(seconds=self.cfg.healthy_hold_s)
            if held and st.status != IncidentStatus.MITIGATED:
                await self._mitigated(st, w, now)
        elif health == "unhealthy":
            if w.health != "unhealthy" or w.unhealthy_since is None:
                w.unhealthy_since, w.healthy_since = now, None
            if st.status == IncidentStatus.MITIGATED:
                await self._relapsed(st, w, now)
        w.health = health  # type: ignore[assignment]
        await self._relocalise(st, w)
        await self._escalate(st, w, now)
        await self._ticket(st, w, now)
        changed = w.model_dump(exclude={"checked_at", "checks"}) != before
        if changed or w.checks % 6 == 1:  # write on a change, and about once a minute to show it is alive
            await self.store.put_section(iid, "watch", w, writer=NAME)
        return changed

    def _note(self, w: WatchSection, text: str) -> None:
        w.notes = [*w.notes, text[:300]][-10:]

    async def _notice(self, st: IncidentState, kind: str, summary: str, reasons: list[str]) -> None:
        now = self.clock()
        await self.notices.save(TriageNotice(
            id=new_id(), kind=kind, status="open", created_at=now, updated_at=now, channel=st.channel,  # type: ignore[arg-type]
            severity=st.severity.label if st.severity else None, summary=summary[:300], incident_id=st.incident_id,
            ticket_id=st.ticket.ticket_id if st.ticket else None, reasons=reasons[:8], actions=["dismiss"],
        ))  # fmt: skip

    async def _mitigated(self, st: IncidentState, w: WatchSection, now: datetime) -> None:
        iid = st.incident_id
        w.mitigated_at, w.status_before = now, st.status.value
        held = round(self.cfg.healthy_hold_s)
        self._note(w, f"{now:%H:%M:%S} healthy for {held} s: mitigated")
        await self.store.set_status(iid, IncidentStatus.MITIGATED)
        await self.store.add_timeline(iid, NAME, f"healthy for {held} s: mitigated (a person still closes it)")
        await self.controller.activity.note(
            iid, "miva_system", f"channel healthy for {held} s: mitigated", outcome="ok"
        )
        await self._notice(st, "mitigated", f"{st.channel or iid} looks healthy again: {iid} mitigated",
                           [f"every check in its scope healthy for {held} s"])  # fmt: skip
        if self.closing is not None:  # the fix goes to the ticket and the SRE is asked to close or keep monitoring
            fresh = await self.store.get(iid)
            await self.closing.open(fresh or st, self.cfg.healthy_hold_s)
        else:
            await self._comment(
                st, f"MIVA: the channel looks healthy again (checked for {held} s); incident mitigated."
            )
        log.info("incident mitigated", extra={"held_s": held})

    async def _relapsed(self, st: IncidentState, w: WatchSection, now: datetime) -> None:
        iid = st.incident_id
        w.relapses += 1
        w.last_relapse_at = now
        back = IncidentStatus(w.status_before) if w.status_before else IncidentStatus.ESCALATED
        if back in (IncidentStatus.MITIGATED, IncidentStatus.CLOSED):
            back = IncidentStatus.ESCALATED
        self._note(w, f"{now:%H:%M:%S} unhealthy again: relapse {w.relapses}")
        await self.store.set_status(iid, back)
        await self.store.add_timeline(iid, NAME, f"unhealthy again after mitigation (relapse {w.relapses})")
        await self.controller.activity.note(
            iid, "miva_system", f"the fault came back after mitigation (relapse {w.relapses})", outcome="failed"
        )
        reasons = ["a check in its scope is failing again"]
        if w.replans_requested < MAX_REPLANS and await self.controller.retry_remediation(iid, "the fault came back"):
            w.replans_requested += 1
            reasons.append("MIVA is planning again")
        if self.closing is not None:
            await self.closing.withdraw(st)
        await self._notice(st, "relapsed", f"{st.channel or iid}: the fault is back on {iid}", reasons)
        await self._comment(st, "MIVA: the fault came back after mitigation; the incident is active again.")
        log.warning("incident relapsed", extra={"relapses": w.relapses})

    async def _relocalise(self, st: IncidentState, w: WatchSection) -> None:
        if self.correlator is None or st.detection is None:
            return
        try:
            sit = await self.correlator.situate(st.detection.signal, st.incident_id, record=False)
        except Exception:  # noqa: BLE001
            log.warning("watcher: T1 failed", exc_info=True)
            return
        old = st.situation
        if sit.status == "inconclusive" and old is not None and old.status == "localised":
            return  # the fault cleared: keep the localisation the incident was worked on
        key = (sit.status, sit.suspected_component, sit.confident)
        if old is not None and key == (old.status, old.suspected_component, old.confident):
            return
        await self.store.put_section(st.incident_id, "situation", sit, writer="correlator")
        self._note(w, f"T1 now: {sit.status} {sit.suspected_component or ''} ({sit.confidence:.2f})")
        ts = st.troubleshooting
        newly_sure = sit.confident and not (old and old.confident)
        if ts and ts.status == "findings" and newly_sure and w.replans_requested < MAX_REPLANS:
            if await self.controller.retry_remediation(st.incident_id, "T1 is now confident about the fault"):
                w.replans_requested += 1
                self._note(w, "findings only before; T1 now confident: planning again")

    async def _escalate(self, st: IncidentState, w: WatchSection, now: datetime) -> None:
        ex = st.execution
        for r in ex.steps if ex else []:
            if r.status != "waiting_approval" or r.n in w.escalated_steps or r.started_at is None:
                continue
            if now - r.started_at < timedelta(seconds=self.cfg.approval_escalate_s):
                continue
            w.escalated_steps.append(r.n)
            waited = round((now - r.started_at).total_seconds())
            self._note(w, f"step {r.n} ({r.tool}) waited {waited} s for approval: escalated")
            await self.store.add_timeline(st.incident_id, NAME, f"step {r.n} ({r.tool}) waiting {waited} s: escalated")
            paged = await self._page(st, f"approval waiting {waited} s for step {r.n} ({r.tool})")
            await self._notice(st, "escalated", f"{st.incident_id}: step {r.n} ({r.tool}) is waiting for approval",
                               [f"waiting {waited} s", paged])  # fmt: skip
            log.warning("approval escalated", extra={"step": r.n, "tool": r.tool, "waited_s": waited})

    async def _page(self, st: IncidentState, reason: str) -> str:
        if self.pager is None or not st.channel:
            return "no pager configured"
        try:
            res = await self.pager.page(
                OnCallPageRequest(channel=st.channel, reason=reason, requested_by="miva:watcher")
            )
        except Exception as e:  # noqa: BLE001
            log.warning("escalation page failed", extra={"error": repr(e)[:200]})
            return "the page failed (see logs)"
        return f"paged {res.person}" if res.paged else (res.detail or "not paged")

    async def _ticket(self, st: IncidentState, w: WatchSection, now: datetime) -> None:
        if self.tickets is None or st.ticket is None or not st.channel:
            return
        if w.ticket_checked_at and now - w.ticket_checked_at < timedelta(seconds=self.cfg.ticket_sync_s):
            return
        w.ticket_checked_at = now
        try:
            open_ids = {t.id for t in await self.tickets.open_on_channel(st.incident_id, st.channel)}
        except Exception as e:  # noqa: BLE001
            log.warning("ticket status unavailable", extra={"error": type(e).__name__})
            return
        status = "open" if st.ticket.ticket_id in open_ids else "closed"
        if status == "closed" and w.ticket_status == "open":
            self._note(w, f"ticket {st.ticket.ticket_id} closed in the ticket system")
            await self.store.add_timeline(
                st.incident_id, NAME, f"ticket {st.ticket.ticket_id} closed in the ticket system"
            )
            await self._notice(st, "ticket_closed",
                               f"{st.ticket.ticket_id} was closed, but {st.incident_id} is still open",
                               ["close the incident too, or reopen the ticket"])  # fmt: skip
        w.ticket_status = status

    async def _comment(self, st: IncidentState, text: str) -> None:
        if self.tickets is None or st.ticket is None:
            return
        try:
            await self.tickets.comment(st.incident_id, st.ticket.ticket_id, text)
        except Exception as e:  # noqa: BLE001
            log.warning("ticket comment failed", extra={"error": type(e).__name__})
