"""The call desk: one call request = phone the ladder (primary, then the next) until someone is reached.

    request    dedupe (one request per incident per `dedupe_s`, at most `max_requests_per_incident`), numbers from
               the private directory (people without one are skipped), MIVA's own number, then the first attempt is
               placed before replying (so a refusal, e.g. a trial account calling an unverified number, comes back to
               the caller at once). The rest runs in the background.
    follow     each attempt is watched until it ends: Twilio's status webhooks when MIVA has a public URL, and polling
               the call either way (the safety net). Then:
                   keypad mode    pressed 1           -> acknowledged (stop)
                                  answered, no 1 / 2  -> next person
                   brief only     answered            -> reached (stop)
                   any mode       no answer / busy / failed -> next person
               Nobody left: unreached (or failed when nothing could be placed at all).

Everything is decided here, in code. The person is identified by the number MIVA dialled, never by what they say.
Calls are kept in memory (one caller agent instance); the incident timeline on the backend is the durable record.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import uuid4

from miva_config.config import CallerSettings
from miva_contracts.caller import ATTEMPT_DONE, PhoneCall, PhoneCallAttempt, PhoneCallRequest, PhoneCallResult
from miva_observability import bind_context, get_logger

from .directory import Entry, PhoneDirectory
from .reporting import CallReporter
from .script import keypad_reply, twiml
from .telephony.interfaces import ProviderCall, Telephony, TelephonyError, state_of

log = get_logger(__name__)
WATCH_MARGIN_S = 30  # past ring + max call time, an attempt that never ends is hung up


class CallRefused(RuntimeError):
    """Nothing can be placed for this request (reported as accepted=False, not raised to the API)."""


@dataclass
class _Live:
    call_id: str
    attempt: PhoneCallAttempt
    changed: asyncio.Event = field(default_factory=asyncio.Event)


def _now() -> datetime:
    return datetime.now(UTC)


class CallDesk:
    def __init__(
        self,
        telephony: Telephony,
        directory: PhoneDirectory,
        reporter: CallReporter,
        cfg: CallerSettings,
        *,
        clock: Callable[[], datetime] = _now,
        keep: int = 200,
    ) -> None:
        self.telephony, self.directory, self.reporter, self.cfg = telephony, directory, reporter, cfg
        self.clock, self.keep = clock, keep
        self.calls: dict[str, PhoneCall] = {}
        self._requests: dict[str, list[datetime]] = {}  # incident -> when calls were requested
        self._live: dict[str, _Live] = {}  # provider ref -> the attempt it is
        self._tasks: set[asyncio.Task] = set()
        self._caller_id: str | None = directory.caller_id

    @property
    def keypad(self) -> bool:
        return bool(self.cfg.public_url)

    def _url(self, call_id: str, what: str) -> str | None:
        return f"{self.cfg.public_url.rstrip('/')}/twilio/calls/{call_id}/{what}" if self.cfg.public_url else None

    # ------------------------------------------------------------------ request
    async def request(self, req: PhoneCallRequest) -> PhoneCallResult:
        now = self.clock()
        asked = self._requests.setdefault(req.incident_id, [])
        if asked and (now - asked[-1]).total_seconds() < self.cfg.dedupe_s:
            last = next((c for c in reversed(self.calls.values()) if c.incident_id == req.incident_id), None)
            log.info("call request deduped", extra={"incident_id": req.incident_id})
            return PhoneCallResult(
                accepted=False, deduped=True, detail="already calling about this incident", call=last
            )
        if len(asked) >= self.cfg.max_requests_per_incident:
            return PhoneCallResult(accepted=False, detail=f"already called {len(asked)} times about this incident")

        ladder = [e for e in (self.directory.find(p) for p in req.people) if e is not None]
        missing = len(req.people) - len(ladder)
        if missing:
            log.warning("no phone number on file", extra={"incident_id": req.incident_id, "people": missing})
        if not ladder:
            return PhoneCallResult(accepted=False, detail="no phone number on file for anyone on the on-call ladder")
        try:
            caller_id = await self._own_number()
        except (CallRefused, TelephonyError) as e:
            return PhoneCallResult(accepted=False, detail=str(e))

        asked.append(now)
        call = PhoneCall(
            call_id=f"CALL-{uuid4().hex[:10]}", incident_id=req.incident_id, created_at=now, updated_at=now
        )
        self._remember(call)
        first = await self._dial(call, req, ladder[0], 1, len(ladder), caller_id)
        if first.state == "failed" and len(ladder) == 1:
            call.state, call.detail = "failed", first.detail
            await self.reporter.report(call, f"Could not call {first.person}: {first.detail}")
            return PhoneCallResult(accepted=False, detail=first.detail, call=call.model_copy(deep=True))
        task = asyncio.create_task(self._follow(call, req, ladder, caller_id), name=f"call-{call.call_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        skipped = f"; {missing} on the rota have no number on file" if missing else ""
        return PhoneCallResult(
            accepted=True, detail=f"calling {first.person}{skipped}", call=call.model_copy(deep=True)
        )

    async def _own_number(self) -> str:
        if self._caller_id is None:
            numbers = await self.telephony.own_numbers()
            if not numbers:
                raise CallRefused("MIVA has no phone number yet: buy one (python -m miva_caller number --buy)")
            self._caller_id = numbers[0]
        return self._caller_id

    def _remember(self, call: PhoneCall) -> None:
        self.calls[call.call_id] = call
        for old in list(self.calls)[: max(0, len(self.calls) - self.keep)]:
            self.calls.pop(old, None)

    def get(self, call_id: str) -> PhoneCall | None:
        c = self.calls.get(call_id)
        return c.model_copy(deep=True) if c else None

    # ------------------------------------------------------------------ one attempt
    async def _dial(
        self, call: PhoneCall, req: PhoneCallRequest, who: Entry, step: int, total: int, caller_id: str
    ) -> PhoneCallAttempt:
        att = PhoneCallAttempt(person=who.name, started_at=self.clock())
        call.attempts.append(att)
        call.updated_at = att.started_at
        try:
            pc = await self.telephony.place(
                who.phone,
                caller_id,
                twiml(req, who.name, self.cfg, self._url(call.call_id, "keypad")),
                status_url=self._url(call.call_id, "status"),
                ring_timeout_s=self.cfg.ring_timeout_s,
                max_call_s=self.cfg.max_call_s,
            )
        except TelephonyError as e:
            att.state, att.ended_at = "failed", self.clock()
            att.detail = f"{e} (Twilio {e.code})" if e.code else str(e)
            log.warning("call not placed", extra={"call_id": call.call_id, "code": e.code, "error": str(e)[:200]})
            return att
        att.provider_ref, att.state = pc.ref, pc.state
        self._live[pc.ref] = _Live(call.call_id, att)
        log.info("calling", extra={"call_id": call.call_id, "call_sid": pc.ref, "step": step, "of": total})
        await self.reporter.report(call, f"Calling {who.name} ({step} of {total} on call)")
        return att

    async def _follow(self, call: PhoneCall, req: PhoneCallRequest, ladder: list[Entry], caller_id: str) -> None:
        with bind_context(incident_id=call.incident_id):
            try:
                for i, who in enumerate(ladder):
                    att = (
                        call.attempts[-1] if i == 0 else await self._dial(call, req, who, i + 1, len(ladder), caller_id)
                    )
                    if att.provider_ref:
                        await self._watch(att)
                    if att.acknowledged:
                        await self._finish(call, "acknowledged", f"{att.person} took the incident (pressed 1)")
                        return
                    if att.answered and not self.keypad:
                        await self._finish(call, "reached", f"{att.person} answered and heard the brief")
                        return
                    if i + 1 < len(ladder):
                        await self.reporter.report(call, f"{att.person}: {self._why(att)}; calling the next person")
                placed = any(a.provider_ref for a in call.attempts)
                if placed:
                    await self._finish(call, "unreached", "nobody on call was reached")
                else:
                    await self._finish(call, "failed", "no call could be placed")
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - a broken follow-up must still leave the call in a final state
                log.exception("call follow-up failed", extra={"call_id": call.call_id})
                await self._finish(call, "failed", f"{type(e).__name__}: {str(e)[:150]}")

    def _why(self, att: PhoneCallAttempt) -> str:
        if att.answered:
            return att.detail or "answered but did not take the incident"
        return {"busy": "busy", "no_answer": "no answer", "failed": att.detail or "the call failed",
                "canceled": "the call was cancelled"}.get(att.state, att.state)  # fmt: skip

    async def _finish(self, call: PhoneCall, state, message: str) -> None:
        call.state, call.detail, call.updated_at = state, message, self.clock()
        log.info("call finished", extra={"call_id": call.call_id, "state": state, "attempts": len(call.attempts)})
        await self.reporter.report(call, message)

    async def _watch(self, att: PhoneCallAttempt) -> None:
        """Until the attempt ends (or its key is pressed): woken by a webhook, else polls the provider."""
        assert att.provider_ref
        live = self._live[att.provider_ref]
        limit = self.cfg.ring_timeout_s + self.cfg.max_call_s + WATCH_MARGIN_S
        try:
            while not (att.state in ATTEMPT_DONE or att.acknowledged):
                if (self.clock() - att.started_at).total_seconds() > limit:
                    await self._hang_up(att, "no end reported in time; hung up")
                    return
                try:
                    await asyncio.wait_for(live.changed.wait(), self.cfg.status_poll_s)
                    live.changed.clear()
                except TimeoutError:
                    try:
                        await self._apply(att, await self.telephony.fetch(att.provider_ref))
                    except TelephonyError as e:
                        log.warning("call status not read", extra={"call_sid": att.provider_ref, "error": str(e)[:200]})
        finally:
            if att.state in ATTEMPT_DONE:
                self._live.pop(att.provider_ref, None)

    async def _hang_up(self, att: PhoneCallAttempt, why: str) -> None:
        assert att.provider_ref
        try:
            await self.telephony.hangup(att.provider_ref)
        except TelephonyError:
            log.warning("hang up failed", extra={"call_sid": att.provider_ref})
        att.state, att.ended_at, att.detail = "canceled", self.clock(), why

    async def _apply(self, att: PhoneCallAttempt, pc: ProviderCall) -> None:
        if pc.state == att.state:
            return
        before = att.answered
        att.state = pc.state
        if pc.state in ("in_progress", "completed"):
            att.answered = True
        if pc.state in ATTEMPT_DONE:
            att.ended_at = self.clock()
            att.duration_s = pc.duration_s
        live = self._live.get(pc.ref)
        call = self.calls.get(live.call_id) if live else None
        if call is not None:
            call.updated_at = self.clock()
            if att.answered and not before:
                await self.reporter.report(call, f"{att.person} answered")

    # ------------------------------------------------------------------ webhooks (signature checked in main.py)
    async def on_status(self, call_id: str, form: dict[str, str]) -> None:
        live = self._live.get(form.get("CallSid", ""))
        if live is None or live.call_id != call_id:
            return
        secs = form.get("CallDuration")
        pc = ProviderCall(form["CallSid"], state_of(form.get("CallStatus")), int(secs) if secs else None)
        await self._apply(live.attempt, pc)
        live.changed.set()

    async def on_keypad(self, call_id: str, form: dict[str, str]) -> str:
        """The key the person pressed. Returns the TwiML to say back."""
        taken, reply = keypad_reply(form.get("Digits", ""), self.cfg)
        live = self._live.get(form.get("CallSid", ""))
        if live is None or live.call_id != call_id:
            return reply
        att = live.attempt
        att.answered, att.acknowledged = True, taken
        att.detail = "took the incident" if taken else "said they cannot take it"
        call = self.calls.get(call_id)
        log.info("keypad", extra={"call_id": call_id, "acknowledged": taken})
        if call is not None and not taken:
            await self.reporter.report(call, f"{att.person} said they cannot take it (pressed another key)")
        live.changed.set()
        return reply

    async def aclose(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
