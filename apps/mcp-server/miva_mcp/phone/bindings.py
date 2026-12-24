"""Binds the `Handset` adapter to the phone tool names. The dispatcher is the only caller: each function takes the
tool's validated args and returns a JSON-safe dict (the `ActionResult.output`)."""

from __future__ import annotations

from miva_contracts.call_audio import (
    AutoAnswerChange,
    CallBrief,
    OwnerRequest,
    ReportEntry,
    ReportUpdate,
    TakenMessage,
)
from miva_contracts.events import CloudEvent, event_name
from miva_contracts.phone import indian_dialable

from ..adapters.interfaces import CallDesk, Handset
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
# The caller agent's own tools (agent phone_caller, miva-wss): its call only, chosen in code by miva-wss.
ANSWER_INCOMING_CALL = "answer_incoming_call"
END_CALL = "end_call"
ASK_OWNER = "ask_owner"
TAKE_MESSAGE = "take_message"
PRESS_MENU_KEY = "press_menu_key"  # a call cue's key (miva-wss code, never the model)
FILL_REPORT, SUBMIT_REPORT = "fill_report", "submit_report"  # a call cue's form (miva-wss checks every value)
# The owner's auto-answer switch (miva-wss): whether MIVA answers incoming calls.
GET_AUTO_ANSWER, SET_AUTO_ANSWER = "get_auto_answer", "set_auto_answer"

PHONE_TOOLS: frozenset[str] = frozenset({
    PHONE_STATUS, LIST_CALLS, DIAL_NUMBER, DIAL_CONTACT, ANSWER_CALL, HANG_UP, HANG_UP_ALL, PUT_ON_HOLD,
    RELEASE_ON_HOLD, SEND_TONES, GET_MISSEDCALLS, LAST_CALLED, GET_CONTACTS, GET_NUMBER, REFRESH_CONTACTS,
    CONNECT_BLUETOOTH, DISCONNECT_BLUETOOTH, RECENT_EVENTS, RELAY_STATUS,
    ANSWER_INCOMING_CALL, END_CALL, ASK_OWNER, TAKE_MESSAGE, PRESS_MENU_KEY, FILL_REPORT, SUBMIT_REPORT,
    GET_AUTO_ANSWER, SET_AUTO_ANSWER,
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


def _desk(d: CallDesk | None) -> CallDesk:
    if d is None:
        raise RuntimeError("miva-wss (the caller agent) is not configured on the MCP server (PHONE_AUDIO_TOKEN)")
    return d


def bind_phone_tools(registry: ToolRegistry, handset: Handset | None, desk: CallDesk | None = None) -> None:
    async def phone_status() -> dict:
        return (await _handset(handset).status()).model_dump(mode="json")

    async def list_calls() -> dict:
        return {"calls": [c.model_dump(mode="json") for c in await _handset(handset).calls()]}

    async def dial_number(number: str, message: str | None = None, contact_name: str | None = None,
                          requested_by: str = "console") -> dict:  # fmt: skip
        dialable = indian_dialable(number)  # checked again here: an approved request is replayed from the store
        if dialable is None:
            raise ValueError("only Indian (+91), toll-free (1800) or non-emergency short codes can be dialled")
        # Every dial MIVA places leaves a brief before it rings: it says why MIVA calls (if it was told) and marks
        # the call as MIVA's (miva-wss joins only MIVA's own calls; one the owner dials from the phone has none).
        if message or desk is not None:  # a message needs miva-wss; without one, no miva-wss = just dial
            brief = CallBrief(number=dialable, message=message or None, contact_name=contact_name,
                              requested_by=requested_by)  # fmt: skip
            await _desk(desk).put_brief(brief)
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

    async def answer_incoming_call(call_id: str) -> dict:
        return (await _handset(handset).answer_call(call_id)).model_dump(mode="json")

    async def end_call(call_id: str) -> dict:
        h = _handset(handset)
        try:
            return (await h.hang_up(call_id)).model_dump(mode="json")
        except RuntimeError as e:  # that call id is gone (the phone renumbered it): end what is up, one call at most
            if "(404)" not in str(e):
                raise
            return (await h.hang_up_all()).model_dump(mode="json")

    async def fill_report(session_id: str, entries: list[dict]) -> dict:
        upd = ReportUpdate(session_id=session_id, entries=[ReportEntry.model_validate(e) for e in entries])
        return (await _desk(desk).report(upd)).model_dump(mode="json")

    async def submit_report(session_id: str) -> dict:
        return (await _desk(desk).report(ReportUpdate(session_id=session_id, submit=True))).model_dump(mode="json")

    async def press_menu_key(key: str) -> dict:
        return (await _handset(handset).send_tones(key)).model_dump(mode="json")

    async def ask_owner(session_id: str, reason: str) -> dict:
        req = OwnerRequest(session_id=session_id, reason=reason)
        return (await _desk(desk).owner_request(req)).model_dump(mode="json")

    async def take_message(session_id: str, message: str, caller_name: str | None = None,
                           callback: str | None = None) -> dict:  # fmt: skip
        msg = TakenMessage(session_id=session_id, message=message, caller_name=caller_name, callback=callback)
        return (await _desk(desk).take_message(msg)).model_dump(mode="json")

    async def get_auto_answer() -> dict:
        return (await _desk(desk).auto_answer()).model_dump(mode="json")

    async def set_auto_answer(enabled: bool, requested_by: str = "console") -> dict:
        change = AutoAnswerChange(enabled=enabled, by=requested_by)
        return (await _desk(desk).set_auto_answer(change)).model_dump(mode="json")

    fns = {
        PHONE_STATUS: phone_status, LIST_CALLS: list_calls, DIAL_NUMBER: dial_number, DIAL_CONTACT: dial_contact,
        ANSWER_CALL: answer_call, HANG_UP: hang_up, HANG_UP_ALL: hang_up_all, PUT_ON_HOLD: put_on_hold,
        RELEASE_ON_HOLD: release_on_hold, SEND_TONES: send_tones, GET_MISSEDCALLS: get_missedcalls,
        LAST_CALLED: last_called, GET_CONTACTS: get_contacts, GET_NUMBER: get_number,
        REFRESH_CONTACTS: refresh_contacts, CONNECT_BLUETOOTH: connect_bluetooth,
        DISCONNECT_BLUETOOTH: disconnect_bluetooth, RECENT_EVENTS: recent_events, RELAY_STATUS: relay_status,
        ANSWER_INCOMING_CALL: answer_incoming_call, END_CALL: end_call, ASK_OWNER: ask_owner,
        TAKE_MESSAGE: take_message, PRESS_MENU_KEY: press_menu_key, FILL_REPORT: fill_report,
        SUBMIT_REPORT: submit_report, GET_AUTO_ANSWER: get_auto_answer, SET_AUTO_ANSWER: set_auto_answer,
    }  # fmt: skip
    assert set(fns) == PHONE_TOOLS
    for name, fn in fns.items():
        registry.register(name, fn)
