"""The three things miva_phone talks to, as ports. Real adapters: telephony.py (PipeWire Telephony), bluetooth.py
(BlueZ), phonebook.py (obexd PBAP). Fakes for tests: miva_phone/testing/fakes.py."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from miva_contracts.phone import PhoneCall


@dataclass(frozen=True)
class PhoneDevice:
    path: str  # BlueZ object path
    address: str  # Bluetooth address (PBAP sessions need it; never returned by the API)
    name: str
    connected: bool


class Telephony(Protocol):
    async def gateway(self) -> str | None:
        """The phone's hands-free audio gateway (object path), None when no phone is connected for calls."""
        ...

    async def audio_link(self) -> str | None: ...

    async def transport(self) -> tuple[str | None, int | None]:
        """The SCO audio link: (state idle | pending | active | error, codec id 1 CVSD / 2 mSBC / 3 LC3-SWB)."""
        ...

    async def calls(self) -> list[PhoneCall]: ...

    async def dial(self, number: str) -> PhoneCall | None:
        """Dial; the new call once the phone reports it (None if it had not appeared in time)."""
        ...

    async def answer(self, call_id: str) -> None: ...
    async def hangup(self, call_id: str) -> None: ...
    async def hangup_all(self) -> None: ...

    async def hold_and_answer(self) -> None:
        """Answer the waiting call, putting the active one on hold (AT+CHLD=2 with a waiting call)."""
        ...

    async def send_tones(self, tones: str) -> None:
        """DTMF on the active call (AT+VTS, one tone at a time)."""
        ...

    async def swap(self) -> None:
        """Hold the active call and resume the held one (AT+CHLD=2); with one call, hold or resume it."""
        ...


class Bluetooth(Protocol):
    async def adapter_powered(self) -> bool: ...
    async def phone(self) -> PhoneDevice | None: ...
    async def connect(self, phone: PhoneDevice) -> None: ...
    async def disconnect(self, phone: PhoneDevice) -> None: ...


class Phonebook(Protocol):
    async def pull(self, address: str, book: str, max_count: int | None = None) -> str:
        """vCard text of one PBAP book: pb (contacts), mch (missed), och (dialled), ich (received), cch (all)."""
        ...
