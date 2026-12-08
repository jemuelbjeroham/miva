"""The phone desk: every tool's logic, in deterministic code. Routes (main.py) only translate HTTP.

Rules enforced here (MIVA's MCP server adds its own policy and approvals on top):
- dial_number dials only an Indian number (+91 and 10 digits), an Indian toll-free number (1800...) or a carrier /
  service short code (121, 198, ...); never an emergency or helpline code (100-109x, 112, 181, 1930, 14567).
- dial_contact resolves the name in the contacts cache; several matches -> 409 with the candidates, never a guess;
  the contact's number must pass the same Indian-number rule.
- one call at a time (409 while a call is up) and dials at least `dial_min_interval_s` apart (429).
- numbers are logged masked.
"""

from __future__ import annotations

import asyncio
import functools
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from miva_config.config import PhoneEdgeSettings
from miva_contracts.phone import (
    LIVE_STATES,
    BluetoothState,
    CallActionResult,
    CallHistoryEntry,
    Contact,
    ContactList,
    ContactMatch,
    ContactsRefreshResult,
    DialResult,
    PhoneCall,
    PhoneStatus,
    indian_dialable,
    mask,
)
from miva_observability import get_logger

from . import vcard
from .contacts import ContactBook
from .errors import DbusError, PhoneError
from .events.intents import CallRegistry, Intents, number_key
from .interfaces import Bluetooth, Phonebook, PhoneDevice, Telephony

log = get_logger(__name__)
LABEL_ORDER = ("mobile", "work", "home", "other")
T = TypeVar("T")


class EventSink:
    """What the desk needs from the events publisher (events/publisher.py EventPublisher)."""

    async def emit(self, name: str, data: dict, *, call_id: str | None = None, subject: str | None = None) -> Any: ...


def command(name: str) -> Callable[[Callable[..., Awaitable[T]]], Callable[..., Awaitable[T]]]:
    """A desk command: when it fails, publish command.failed (then raise as before)."""

    def deco(fn: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        @functools.wraps(fn)
        async def run(self: PhoneDesk, *args: Any, **kwargs: Any) -> T:
            try:
                return await fn(self, *args, **kwargs)
            except PhoneError as e:
                line = kwargs.get("call_id") or (args[0] if args and name in ("answer_call", "hang_up") else None)
                cid = self.registry.get(line) if line else None
                await self._emit("command.failed.v1", {"command": name, "call_id": cid, "error": e.detail,
                                                       "status": e.status}, call_id=cid, subject="command")  # fmt: skip
                raise

        return run

    return deco


class PhoneDesk:
    def __init__(
        self,
        telephony: Telephony,
        bluetooth: Bluetooth,
        phonebook: Phonebook,
        contacts: ContactBook,
        cfg: PhoneEdgeSettings,
        *,
        clock: Callable[[], float] = time.monotonic,
        events: EventSink | None = None,
        intents: Intents | None = None,
        registry: CallRegistry | None = None,
    ) -> None:
        self.tel, self.bt, self.pb, self.book = telephony, bluetooth, phonebook, contacts
        self.cfg, self.clock = cfg, clock
        self.events = events
        self.intents = intents or Intents()
        self.registry = registry or CallRegistry()
        self._dial_lock = asyncio.Lock()
        self._last_dial: float | None = None

    async def _emit(self, name: str, data: dict, *, call_id: str | None = None, subject: str | None = None) -> None:
        """Publish an event; a publishing problem never fails the command that caused it."""
        if self.events is None:
            return
        try:
            await self.events.emit(name, data, call_id=call_id, subject=subject)
        except Exception:  # noqa: BLE001
            log.warning("event not published", extra={"type": name}, exc_info=True)

    # ---- status / bluetooth -------------------------------------------------------------------------------------
    async def _phone(self) -> PhoneDevice:
        phone = await self.bt.phone()
        if phone is None:
            raise PhoneError(404, "no paired phone that can carry calls (pair it once with bluetoothctl)")
        return phone

    async def bluetooth_state(self) -> BluetoothState:
        phone = await self.bt.phone()
        return BluetoothState(
            paired=phone is not None,
            connected=bool(phone and phone.connected),
            phone_name=phone.name if phone else None,
            telephony=await self.tel.gateway() is not None,
        )

    async def status(self) -> PhoneStatus:
        return PhoneStatus(
            adapter_powered=await self.bt.adapter_powered(),
            bluetooth=await self.bluetooth_state(),
            audio_link=await self.tel.audio_link(),
            calls=await self.tel.calls(),
            contacts_cached=len(self.book.contacts),
            contacts_refreshed_at=self.book.refreshed_at,
        )

    @command("connect_bluetooth")
    async def connect(self) -> BluetoothState:
        phone = await self._phone()
        if not phone.connected:
            try:
                await self.bt.connect(phone)
            except (DbusError, TimeoutError) as e:
                raise PhoneError(502, f"the phone did not connect: {e}") from e
        deadline = self.clock() + self.cfg.connect_wait_s
        while await self.tel.gateway() is None and self.clock() < deadline:  # noqa: ASYNC110 - polling D-Bus
            await asyncio.sleep(0.5)
        state = await self.bluetooth_state()
        log.info("bluetooth connect", extra={"connected": state.connected, "telephony": state.telephony})
        return state

    @command("disconnect_bluetooth")
    async def disconnect(self) -> BluetoothState:
        phone = await self._phone()
        if phone.connected:
            self.intents.mark("disconnect")
            try:
                await self.bt.disconnect(phone)
            except (DbusError, TimeoutError) as e:
                raise PhoneError(502, f"the phone did not disconnect: {e}") from e
        state = await self.bluetooth_state()
        log.info("bluetooth disconnect", extra={"connected": state.connected})
        return state

    # ---- calls ----------------------------------------------------------------------------------------------------
    async def calls(self) -> list[PhoneCall]:
        return await self.tel.calls()

    @command("dial_number")
    async def dial_number(self, number: str) -> DialResult:
        dial = indian_dialable(number)
        if dial is None:
            raise PhoneError(
                422,
                "only Indian numbers (+91 and 10 digits), toll-free (1800...) or non-emergency short codes can be "
                "dialled",
            )
        return await self._dial(dial, None)

    @command("dial_contact")
    async def dial_contact(self, name: str, label: str | None = None) -> DialResult:
        contact = await self._one_contact(name)
        numbers = sorted(contact.numbers, key=lambda n: LABEL_ORDER.index(n.label) if n.label in LABEL_ORDER else 9)
        if label:
            numbers = [n for n in numbers if n.label == label.casefold()]
            if not numbers:
                raise PhoneError(404, f"{contact.name} has no {label} number", extra={"contact": contact.model_dump()})
        for n in numbers:
            if dial := indian_dialable(n.number):
                return await self._dial(dial, contact.name)
        raise PhoneError(422, f"{contact.name} has no Indian or toll-free number that can be dialled")

    async def _dial(self, number: str, name: str | None) -> DialResult:
        async with self._dial_lock:
            if await self.tel.gateway() is None:
                raise PhoneError(503, "the phone is not connected for calls (connect_bluetooth first)")
            live = [c for c in await self.tel.calls() if c.state != "disconnected"]
            if live:
                raise PhoneError(409, "a call is already in progress", extra={"calls": [c.model_dump() for c in live]})
            now = self.clock()
            if self._last_dial is not None and now - self._last_dial < self.cfg.dial_min_interval_s:
                raise PhoneError(429, "dialled too recently; try again in a few seconds")
            self._last_dial = now
            self.intents.mark("dial", number_key(number))
            try:
                call = await self.tel.dial(number)
            except (DbusError, RuntimeError, TimeoutError) as e:
                log.warning("dial failed", extra={"number": mask(number), "error": str(e)})
                raise PhoneError(502, f"the phone refused the dial: {e}") from e
            if call is not None and name and not call.name:
                call = call.model_copy(update={"name": name})
            log.info("dialled", extra={"number": mask(number), "by_name": name is not None,
                                       "state": call.state if call else "not seen yet"})  # fmt: skip
            return DialResult(number=number, name=name, call=call)

    # ---- call control ---------------------------------------------------------------------------------------------
    async def _live(self) -> list[PhoneCall]:
        if await self.tel.gateway() is None:
            raise PhoneError(503, "the phone is not connected for calls (connect_bluetooth first)")
        return [c for c in await self.tel.calls() if c.state in LIVE_STATES]

    @staticmethod
    def _pick(calls: list[PhoneCall], call_id: str | None, states: tuple[str, ...], what: str) -> PhoneCall:
        """The call an action applies to: the one named, else the only call in `states`. Never a guess."""
        if call_id is not None:
            call = next((c for c in calls if c.id == call_id), None)
            if call is None:
                raise PhoneError(404, f"no call {call_id}", extra={"calls": [c.model_dump() for c in calls]})
            if call.state not in states:
                raise PhoneError(409, f"call {call_id} is {call.state}, not {what}")
            return call
        fits = [c for c in calls if c.state in states]
        if not fits:
            raise PhoneError(404, f"no {what} call", extra={"calls": [c.model_dump() for c in calls]})
        if len(fits) > 1:
            raise PhoneError(409, f"{len(fits)} {what} calls; say which one (call_id)",
                             extra={"candidates": [c.model_dump() for c in fits]})  # fmt: skip
        return fits[0]

    async def _do(self, action: str, op, call_id: str | None, gone: set[str] | None = None) -> CallActionResult:
        """Run a call action, then report the calls. `gone`: calls this action ends; the report waits (up to
        hangup_wait_s) until the phone has dropped them, so the result never shows a call that is already ending."""
        try:
            await op()
        except LookupError as e:
            raise PhoneError(404, str(e)) from e
        except DbusError as e:
            status = (
                409 if "InvalidState" in e.name or "InProgress" in e.name else 501 if "NotSupported" in e.name else 502
            )
            raise PhoneError(status, f"the phone refused {action}: {e.message or e.name}") from e
        except (RuntimeError, TimeoutError) as e:
            raise PhoneError(502, f"the phone refused {action}: {e}") from e
        if self.cfg.action_settle_s:
            await asyncio.sleep(self.cfg.action_settle_s)
        calls = await self.tel.calls()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.cfg.hangup_wait_s
        while gone and any(c.id in gone and c.state != "disconnected" for c in calls) and loop.time() < deadline:
            await asyncio.sleep(0.2)
            calls = await self.tel.calls()
        log.info("call action", extra={"action": action, "call_id": call_id, "calls": len(calls)})
        return CallActionResult(action=action, call_id=call_id, calls=calls)  # type: ignore[arg-type]

    @command("answer_call")
    async def answer_call(self, call_id: str | None = None) -> CallActionResult:
        live = await self._live()
        call = self._pick(live, call_id, ("incoming", "waiting"), "ringing")
        self.intents.mark("answer", call.id)
        if call.state == "waiting":  # another call is up: answering puts that one on hold
            return await self._do("answer_call", self.tel.hold_and_answer, call.id)
        return await self._do("answer_call", lambda: self.tel.answer(call.id), call.id)

    @command("hang_up")
    async def hang_up(self, call_id: str | None = None) -> CallActionResult:
        live = await self._live()
        call = self._pick(live, call_id, ("dialing", "alerting", "active", "held", "incoming", "waiting"), "live")
        self.intents.mark("hangup", call.id)
        return await self._do("hang_up", lambda: self.tel.hangup(call.id), call.id, gone={call.id})

    @command("hang_up_all")
    async def hang_up_all(self) -> CallActionResult:
        live = await self._live()
        if not live and await self.tel.audio_link() not in ("active", "pending"):
            raise PhoneError(404, "no call to hang up")
        # No call listed but the call audio is up: a call the edge cannot see. HangupAll goes to the gateway, not to
        # a call, so it still ends it (a stuck call must always be endable from MIVA).
        for c in live:
            self.intents.mark("hangup", c.id)
        return await self._do("hang_up_all", self.tel.hangup_all, None, gone={c.id for c in live})

    @command("put_on_hold")
    async def put_on_hold(self) -> CallActionResult:
        live = await self._live()
        if any(c.state == "held" for c in live):
            raise PhoneError(409, "a call is already on hold: release_on_hold swaps the two calls")
        active = [c for c in live if c.state == "active"]
        if not active:
            raise PhoneError(404, "no active call to put on hold")
        try:
            return await self._do("put_on_hold", self.tel.swap, active[0].id if len(active) == 1 else None)
        except PhoneError as e:
            if e.status == 409 and len(live) == 1:  # PipeWire 1.4.2 only swaps two calls: it cannot hold the only one
                raise PhoneError(501, "the phone edge cannot hold a call when it is the only call (PipeWire only "
                                      "swaps two calls); hang up or keep the call") from e  # fmt: skip
            raise

    @command("send_tones")
    async def send_tones(self, tones: str) -> CallActionResult:
        """Keypad tones on the active call (menus, extensions). Tones may be a PIN: only their count is logged."""
        tones = tones.upper()
        if not tones or any(t not in "0123456789*#ABCD" for t in tones):
            raise PhoneError(422, "tones are 0-9, *, # and A-D")
        live = await self._live()
        active = [c for c in live if c.state == "active"]
        if not active:
            raise PhoneError(404, "no active call to send tones to")
        log.info("sending tones", extra={"count": len(tones)})
        out = await self._do("send_tones", lambda: self.tel.send_tones(tones), active[0].id)
        cid = self.registry.get(active[0].id)
        await self._emit("call.dtmf_sent.v1", {"call_id": cid or active[0].id, "line": active[0].id, "digits": tones},
                         call_id=cid)  # fmt: skip
        return out

    @command("release_on_hold")
    async def release_on_hold(self) -> CallActionResult:
        """Resume the held call. If another call is active, that one goes on hold (the phone swaps them)."""
        live = await self._live()
        held = [c for c in live if c.state == "held"]
        if not held:
            raise PhoneError(404, "no call on hold")
        return await self._do("release_on_hold", self.tel.swap, held[0].id if len(held) == 1 else None)

    # ---- contacts & history ---------------------------------------------------------------------------------------
    async def _pull(self, book: str, max_count: int | None = None) -> str:
        phone = await self._phone()
        if not phone.connected:
            raise PhoneError(503, "the phone is not connected (connect_bluetooth first)")
        try:
            return await self.pb.pull(phone.address, book, max_count)
        except TimeoutError as e:
            raise PhoneError(504, "the phone did not answer in time; allow contact access on the phone") from e
        except (DbusError, RuntimeError, OSError) as e:
            raise PhoneError(502, f"the phone refused the phonebook request: {e}") from e

    async def get_contacts(self, refresh: bool = False) -> ContactList:
        """The whole contacts cache; pulled from the phone first if it is empty or `refresh` is asked."""
        if refresh or not self.book.contacts:
            await self.refresh_contacts()
        return ContactList(refreshed_at=self.book.refreshed_at, contacts=self.book.contacts)

    async def refresh_contacts(self) -> ContactsRefreshResult:
        contacts = vcard.contacts(await self._pull("pb"))
        await asyncio.to_thread(self.book.replace, contacts)
        n = sum(len(c.numbers) for c in contacts)
        log.info("contacts refreshed", extra={"contacts": len(contacts), "numbers": n})
        await self._emit("contacts.synced.v1", {"count": len(contacts)})
        assert self.book.refreshed_at is not None
        return ContactsRefreshResult(contacts=len(contacts), numbers=n, refreshed_at=self.book.refreshed_at)

    async def _one_contact(self, name: str) -> Contact:
        found = (await self.get_number(name)).contacts
        if len(found) > 1:
            raise PhoneError(409, f"{len(found)} contacts match {name!r}; say which one",
                             extra={"candidates": [c.name for c in found]})  # fmt: skip
        return found[0]

    async def get_number(self, name: str) -> ContactMatch:
        if not self.book.contacts:
            await self.refresh_contacts()  # first use: nothing cached yet
        found = self.book.find(name)
        if not found:
            raise PhoneError(404, f"no contact matches {name!r}")
        return ContactMatch(query=name, contacts=found)

    async def missed_calls(self, limit: int = 10) -> list[CallHistoryEntry]:
        limit = max(1, min(limit, self.cfg.history_limit))
        entries = vcard.history(await self._pull("mch", self.cfg.history_limit), "missed")
        await self._emit("history.synced.v1", {"count": len(entries), "types": ["missed"]})
        return entries[:limit]

    async def last_called(self) -> CallHistoryEntry | None:
        entries = vcard.history(await self._pull("och", self.cfg.history_limit), "dialed")
        await self._emit("history.synced.v1", {"count": len(entries), "types": ["dialed"]})
        return entries[0] if entries else None
