"""The call tracker: compare two snapshots of the phone and say what happened, as catalogue events.
Pure and deterministic (a clock is passed in): every rule here is unit-tested without D-Bus.

    phone link up / down              phone.connected / phone.disconnected
    SCO state change                  audio.transport_changed
    a new call object                 call.incoming | call.waiting | call.dialing (+ call.alerting / call.active
                                      when it is first seen already further on)
    state change of a call            call.alerting | call.active | call.held | call.resumed
    a call object gone                call.ended (+ call.missed: an incoming call that never connected and
                                      that MIVA did not reject)
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from miva_contracts.phone import PhoneCall

from .intents import CallRegistry, Intents, number_key

CODECS = {1: "CVSD", 2: "mSBC", 3: "LC3-SWB"}
Emitted = tuple[str, str | None, dict]  # (event name, call_id or None, data)


def mask_address(address: str | None) -> str:
    if not address or len(address) < 5:
        return "unknown"
    return f"{address[:2]}:…:{address[-2:]}"


@dataclass(frozen=True)
class Snapshot:
    phone_up: bool  # the phone's hands-free gateway is there (calls possible)
    phone_name: str | None = None
    phone_address: str | None = None
    transport: str | None = None
    codec: int | None = None
    calls: tuple[PhoneCall, ...] = ()


@dataclass
class _Track:
    call_id: str
    state: str
    number: str | None
    name: str | None
    incoming: bool
    seen_at: float
    active_at: float | None = None
    answered: bool = False


@dataclass
class CallTracker:
    intents: Intents
    registry: CallRegistry
    name_of: Callable[[str | None], str | None] = lambda _n: None  # number -> contact name
    _phone_up: bool | None = None
    _transport: str | None = None
    _calls: dict[str, _Track] = field(default_factory=dict)

    def update(self, snap: Snapshot, now: float) -> list[Emitted]:
        out: list[Emitted] = []
        self._phone(snap, out)
        self._audio(snap, out)
        self._call_changes(snap, now, out)
        return out

    # ---- phone & audio --------------------------------------------------------------------------------------------
    def _phone(self, snap: Snapshot, out: list[Emitted]) -> None:
        if snap.phone_up == self._phone_up:
            return
        phone = mask_address(snap.phone_address)
        if snap.phone_up:
            out.append(("phone.connected.v1", None,
                        {"phone": phone, "name": snap.phone_name, "codec": CODECS.get(snap.codec or 0)}))  # fmt: skip
        elif self._phone_up is not None:  # first look and down: nothing happened, it just is down
            reason = "requested" if self.intents.take("disconnect") else "link_lost"
            out.append(("phone.disconnected.v1", None, {"phone": phone, "reason": reason}))
        self._phone_up = snap.phone_up

    def _audio(self, snap: Snapshot, out: list[Emitted]) -> None:
        if snap.transport == self._transport:
            return
        if snap.transport is not None and self._transport is not None:
            out.append(("audio.transport_changed.v1", None,
                        {"state": snap.transport, "codec": CODECS.get(snap.codec or 0)}))  # fmt: skip
        self._transport = snap.transport

    # ---- calls ----------------------------------------------------------------------------------------------------
    def _call_changes(self, snap: Snapshot, now: float, out: list[Emitted]) -> None:
        current = {c.id: c for c in snap.calls if c.state != "disconnected"}
        for line, call in current.items():
            track = self._calls.get(line)
            if track is None:
                self._calls[line] = self._new(line, call, now, out)
            elif call.state != track.state:
                self._changed(line, track, call, now, out)
        for line in [x for x in self._calls if x not in current]:
            self._ended(line, self._calls.pop(line), now, out)

    def _who_answered(self, line: str, track: _Track) -> str:
        if self.intents.take("answer", line):
            return "miva"
        return "phone" if track.incoming else "remote"

    def _new(self, line: str, call: PhoneCall, now: float, out: list[Emitted]) -> _Track:
        cid = self.registry.assign(line)
        name = call.name or self.name_of(call.number)
        incoming = call.state in ("incoming", "waiting") or call.incoming
        t = _Track(cid, call.state, call.number, name, incoming, now)
        base = {"call_id": cid, "line": line}
        if call.state == "incoming":
            out.append(("call.incoming.v1", cid, base | self._who(call, name)))
        elif call.state == "waiting":
            active = next((x.call_id for x in self._calls.values() if x.state == "active"), None)
            out.append(("call.waiting.v1", cid, base | self._who(call, name) | {"active_call_id": active}))
        else:  # an outgoing call (dialing / alerting), or one already connected when first seen
            by = "miva" if self.intents.take("dial", number_key(call.number)) else "phone"
            out.append(("call.dialing.v1", cid, base | {"number": call.number, "initiated_by": by}))
            if call.state in ("alerting", "active", "held"):
                out.append(("call.alerting.v1", cid, base))
            if call.state in ("active", "held"):
                t.active_at, t.answered = now, True
                out.append(("call.active.v1", cid, base | {"answered_by": "remote"}))
            if call.state == "held":
                out.append(("call.held.v1", cid, base))
        return t

    def _who(self, call: PhoneCall, name: str | None) -> dict:
        return {"number": call.number, "name": name, "known_contact": self.name_of(call.number) is not None}

    def _changed(self, line: str, t: _Track, call: PhoneCall, now: float, out: list[Emitted]) -> None:
        base = {"call_id": t.call_id, "line": line}
        before, t.state = t.state, call.state
        if call.state == "alerting":
            out.append(("call.alerting.v1", t.call_id, base))
        elif call.state == "active" and before == "held":
            out.append(("call.resumed.v1", t.call_id, base))
        elif call.state == "active":
            t.active_at, t.answered = now, True
            out.append(("call.active.v1", t.call_id, base | {"answered_by": self._who_answered(line, t)}))
        elif call.state == "held":
            if not t.answered:  # held straight from waiting (answer-and-hold elsewhere): it connected first
                t.active_at, t.answered = now, True
            out.append(("call.held.v1", t.call_id, base))

    def _ended(self, line: str, t: _Track, now: float, out: list[Emitted]) -> None:
        by_miva = self.intents.take("hangup", line)
        if by_miva:
            reason = "rejected_by_miva" if t.incoming and not t.answered else "hung_up_by_miva"
        else:
            reason = "ended"
        duration = round(now - t.active_at, 1) if t.active_at is not None else 0.0
        base = {"call_id": t.call_id, "line": line}
        out.append(("call.ended.v1", t.call_id, base | {"reason": reason, "duration_s": duration,
                                                        "answered": t.answered}))  # fmt: skip
        if t.incoming and not t.answered and reason != "rejected_by_miva":
            ring = round(now - t.seen_at, 1)
            missed = {"number": t.number, "name": t.name, "ring_duration_s": ring}
            out.append(("call.missed.v1", t.call_id, base | missed))
        self.registry.release(line)
