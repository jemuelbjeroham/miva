"""Binds the `Handset` adapter to the phone tool names. The dispatcher is the only caller: each function takes the
tool's validated args and returns a JSON-safe dict (the `ActionResult.output`)."""

from __future__ import annotations

from miva_contracts.events import CloudEvent, event_name
from miva_contracts.phone import indian_dialable

from ..adapters.interfaces import Handset
from ..registry import ToolRegistry

# Tool names = the edge's operation ids (apps/phone-edge/miva_phone/main.py); also policies/actions.yaml keys.
PHONE_STATUS = "phone_status"
LIST_CALLS = "list_calls"
DIAL_NUMBER = "dial_number"
DIAL_CONTACT = "dial_contact"
ANSWER_CALL = "answer_call"
HANG_UP = "hang_up"
HANG_UP_ALL = "hang_up_all"
PUT_ON_HOLD = "put_on_hold"
RELEASE_ON_HOLD = "release_on_hold"
SEND_TONES = "send_tones"
GET_MISSEDCALLS = "get_missedcalls"
LAST_CALLED = "last_called"
GET_CONTACTS = "get_contacts"
GET_NUMBER = "get_number"
REFRESH_CONTACTS = "refresh_contacts"
CONNECT_BLUETOOTH = "connect_bluetooth"
DISCONNECT_BLUETOOTH = "disconnect_bluetooth"
RECENT_EVENTS = "recent_events"
RELAY_STATUS = "relay_status"

PHONE_TOOLS: frozenset[str] = frozenset({
    PHONE_STATUS, LIST_CALLS, DIAL_NUMBER, DIAL_CONTACT, ANSWER_CALL, HANG_UP, HANG_UP_ALL, PUT_ON_HOLD,
    RELEASE_ON_HOLD, SEND_TONES, GET_MISSEDCALLS, LAST_CALLED, GET_CONTACTS, GET_NUMBER, REFRESH_CONTACTS,
    CONNECT_BLUETOOTH, DISCONNECT_BLUETOOTH, RECENT_EVENTS, RELAY_STATUS,
})  # fmt: skip


def redact_event(ev: CloudEvent) -> dict:
    """An event as an agent may see it: keypad digits (PINs, extensions) are replaced by their count."""
    out = ev.model_dump(mode="json")
    if event_name(ev.type).startswith("call.dtmf_sent") and isinstance(out.get("data"), dict):
        digits = out["data"].pop("digits", None)
        out["data"]["keys"] = len(digits) if isinstance(digits, str) else 0
    return out


def _handset(h: Handset | None) -> Handset:
    if h is None:
        raise RuntimeError("the phone edge is not configured on the MCP server (PHONE_EDGE_TOKEN)")
    return h


def bind_phone_tools(registry: ToolRegistry, handset: Handset | None) -> None:
    async def phone_status() -> dict:
        return (await _handset(handset).status()).model_dump(mode="json")

    async def list_calls() -> dict:
        return {"calls": [c.model_dump(mode="json") for c in await _handset(handset).calls()]}

    async def dial_number(number: str) -> dict:
        dialable = indian_dialable(number)  # checked again here: an approved request is replayed from the store
        if dialable is None:
            raise ValueError("only Indian (+91), toll-free (1800) or non-emergency short codes can be dialled")
        return (await _handset(handset).dial_number(dialable)).model_dump(mode="json")

    async def dial_contact(name: str, label: str | None = None) -> dict:
        return (await _handset(handset).dial_contact(name, label)).model_dump(mode="json")

    async def answer_call(call_id: str | None = None) -> dict:
        return (await _handset(handset).answer_call(call_id)).model_dump(mode="json")

    async def hang_up(call_id: str | None = None) -> dict:
        return (await _handset(handset).hang_up(call_id)).model_dump(mode="json")

    async def hang_up_all() -> dict:
        return (await _handset(handset).hang_up_all()).model_dump(mode="json")

    async def put_on_hold() -> dict:
        return (await _handset(handset).put_on_hold()).model_dump(mode="json")

    async def release_on_hold() -> dict:
        return (await _handset(handset).release_on_hold()).model_dump(mode="json")

    async def send_tones(tones: str) -> dict:
        return (await _handset(handset).send_tones(tones)).model_dump(mode="json")

    async def get_missedcalls(limit: int = 10) -> dict:
        return {"missed": [e.model_dump(mode="json") for e in await _handset(handset).missed_calls(limit)]}

    async def last_called() -> dict:
        last = await _handset(handset).last_called()
        return {"last": last.model_dump(mode="json") if last else None}

    async def get_contacts(refresh: bool = False) -> dict:
        return (await _handset(handset).get_contacts(refresh)).model_dump(mode="json")

    async def get_number(name: str) -> dict:
        return (await _handset(handset).get_number(name)).model_dump(mode="json")

    async def refresh_contacts() -> dict:
        return (await _handset(handset).refresh_contacts()).model_dump(mode="json")

    async def connect_bluetooth() -> dict:
        return (await _handset(handset).connect()).model_dump(mode="json")

    async def disconnect_bluetooth() -> dict:
        return (await _handset(handset).disconnect()).model_dump(mode="json")

    async def recent_events(limit: int = 20, type: str | None = None) -> dict:
        return {"events": [redact_event(e) for e in await _handset(handset).recent_events(limit, type)]}

    async def relay_status() -> dict:
        return (await _handset(handset).relay_status()).model_dump(mode="json")

    fns = {
        PHONE_STATUS: phone_status, LIST_CALLS: list_calls, DIAL_NUMBER: dial_number, DIAL_CONTACT: dial_contact,
        ANSWER_CALL: answer_call, HANG_UP: hang_up, HANG_UP_ALL: hang_up_all, PUT_ON_HOLD: put_on_hold,
        RELEASE_ON_HOLD: release_on_hold, SEND_TONES: send_tones, GET_MISSEDCALLS: get_missedcalls,
        LAST_CALLED: last_called, GET_CONTACTS: get_contacts, GET_NUMBER: get_number,
        REFRESH_CONTACTS: refresh_contacts, CONNECT_BLUETOOTH: connect_bluetooth,
        DISCONNECT_BLUETOOTH: disconnect_bluetooth, RECENT_EVENTS: recent_events, RELAY_STATUS: relay_status,
    }  # fmt: skip
    assert set(fns) == PHONE_TOOLS
    for name, fn in fns.items():
        registry.register(name, fn)
