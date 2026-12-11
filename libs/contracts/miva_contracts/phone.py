"""miva_phone (apps/phone-edge, the Linux phone edge): the phone tools' wire models and the Indian-number rule.

MIVA's side (MCP tools) and the edge share these, so a request is checked the same way on both sides of the wire.
Numbers are personal data: callers log them masked (`mask`).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

_FORMATTING = re.compile(r"[\s\-().]")
_INDIAN = re.compile(r"^\+91[1-9]\d{9}$")  # +91 and a 10-digit national number (mobiles 6-9, landlines 1-5 STD)
_TOLL_FREE = re.compile(r"^(?:\+91|0)?(1800\d{6,7})$")  # 1800 toll-free, dialled without the country code
_SHORT_CODE = re.compile(r"^1\d{2,4}$")  # carrier / service short codes: 121, 198, 199, 1909 ...
# Emergency and helpline numbers MIVA must never dial, whatever it is asked: every 10x / 10xx code (police 100,
# fire 101, ambulance 102, 108, women 1091, child 1098, disaster 1070 / 1077 / 1078, road accident 1073, ...),
# the national emergency number 112, the women's helpline 181, cyber crime 1930 and the elder helpline 14567.
_NEVER_DIAL_PREFIX = "10"
_NEVER_DIAL = frozenset({"112", "181", "1930", "14567"})


def clean_number(raw: str) -> str:
    """Drop spaces, dashes, dots and brackets; keep a leading + and the digits."""
    return _FORMATTING.sub("", raw.strip())


def is_emergency(code: str) -> bool:
    """An emergency or helpline short code (never dialled by MIVA)."""
    return code.startswith(_NEVER_DIAL_PREFIX) or code in _NEVER_DIAL


def indian_dialable(raw: str) -> str | None:
    """The number to dial if `raw` is an Indian number (+91 and 10 digits), an Indian toll-free number (1800...) or a
    carrier / service short code (1 and 2-4 more digits, e.g. 121), else None. Toll-free numbers come back without
    the country code, the way they are dialled from an Indian SIM. Emergency and helpline codes are always None."""
    n = clean_number(raw)
    if m := _TOLL_FREE.match(n):  # first: +91 1800... is also "+91 and 10 digits"
        return m.group(1)
    if _SHORT_CODE.match(n):
        return None if is_emergency(n) or n.startswith(("1800", "1860")) else n
    if _INDIAN.match(n):
        return n
    return None


def normalise_number(raw: str) -> str:
    """A phonebook number in a comparable form: Indian numbers as +91XXXXXXXXXX where that is unambiguous."""
    n = clean_number(raw)
    if n.startswith("00"):
        n = "+" + n[2:]
    if re.fullmatch(r"[6-9]\d{9}", n):
        return "+91" + n
    if re.fullmatch(r"0[1-9]\d{9}", n):
        return "+91" + n[1:]
    if re.fullmatch(r"91[1-9]\d{9}", n):
        return "+" + n
    return n


def mask(number: str | None) -> str:
    """For logs: +91…581."""
    if not number:
        return "-"
    n = clean_number(number)
    return f"{n[:3]}…{n[-3:]}" if len(n) > 6 else "…"


CallState = Literal["dialing", "alerting", "active", "held", "incoming", "waiting", "disconnected", "unknown"]
CallKind = Literal["missed", "dialed", "received", "unknown"]


class DialNumberRequest(BaseModel):
    number: str = Field(
        min_length=3, max_length=32, description="An Indian number (+91...), toll-free (1800...) or short code (121)"
    )


class DialContactRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80, description="The contact's name as saved on the phone")
    label: str | None = Field(default=None, max_length=20, description="mobile | home | work | other")


class PhoneCall(BaseModel):
    id: str  # the telephony object path's last part (call1, call2, ...)
    number: str | None = None
    name: str | None = None
    state: CallState = "unknown"
    incoming: bool = False
    multiparty: bool = False  # part of a conference call


LIVE_STATES = ("dialing", "alerting", "active", "held", "incoming", "waiting")


class CallTarget(BaseModel):
    """Which call an action is for. None: the only call the action can apply to (else 409 with the candidates)."""

    call_id: str | None = Field(default=None, max_length=40)


CallAction = Literal["answer_call", "hang_up", "hang_up_all", "put_on_hold", "release_on_hold", "send_tones"]


class SendTonesRequest(BaseModel):
    """Keypad presses during a call (IVR menus, extensions): 0-9, *, #, A-D."""

    tones: str = Field(min_length=1, max_length=32, pattern=r"^[0-9*#A-Da-d]+$")


class CallActionResult(BaseModel):
    action: CallAction
    call_id: str | None = None  # the call it was applied to (None: all calls / the phone's own choice)
    calls: list[PhoneCall] = Field(default_factory=list)  # the calls right after the action


class DialResult(BaseModel):
    number: str  # what was dialled
    name: str | None = None  # the contact, when dialled by name
    call: PhoneCall | None = None  # None: the phone took the dial but the call had not appeared yet


class ContactNumber(BaseModel):
    number: str
    label: str = "other"  # mobile | home | work | other


class Contact(BaseModel):
    name: str
    numbers: list[ContactNumber] = Field(default_factory=list)


class ContactMatch(BaseModel):
    query: str
    contacts: list[Contact]


class ContactList(BaseModel):
    """The whole contacts cache (get_contacts), e.g. for MIVA to keep its own copy."""

    refreshed_at: datetime | None = None
    contacts: list[Contact] = Field(default_factory=list)


class ContactsRefreshResult(BaseModel):
    contacts: int
    numbers: int
    refreshed_at: datetime


class CallHistoryEntry(BaseModel):
    kind: CallKind = "unknown"
    name: str | None = None
    number: str | None = None
    at: datetime | None = None  # the phone's local time


class BluetoothState(BaseModel):
    paired: bool
    connected: bool
    phone_name: str | None = None
    telephony: bool = False  # the phone's hands-free gateway is up (calls can be placed)


class PhoneStatus(BaseModel):
    adapter_powered: bool
    bluetooth: BluetoothState
    audio_link: str | None = None  # the SCO transport: idle | active | ...
    calls: list[PhoneCall] = Field(default_factory=list)
    contacts_cached: int = 0
    contacts_refreshed_at: datetime | None = None


class PhoneControlRequest(BaseModel):
    """Backend -> MCP server internal route (POST /internal/phone/controls, bearer MCP_INTERNAL_TOKEN): a person's own
    phone control on the SRE console. `by` is the signed-in user, from the backend's session, never a model."""

    tool: Literal["phone_status", "connect_bluetooth", "disconnect_bluetooth"]
    by: str = Field(min_length=1, max_length=120)
