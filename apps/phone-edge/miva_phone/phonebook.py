"""Contacts and call history over PBAP (Phonebook Access), through obexd on the session bus.

One pull = CreateSession(phone, PBAP) -> Select("int", book) -> PullAll -> wait for the transfer -> read the vCard
file obexd wrote -> delete it -> RemoveSession. The first pull makes the phone ask "allow access to contacts and
call history?": until someone taps Allow, the pull fails or times out.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path

from dbus_fast import Variant

from .dbus import Dbus
from .errors import DbusError

DEST = "org.bluez.obex"
CLIENT = "org.bluez.obex.Client1"
PBAP = "org.bluez.obex.PhonebookAccess1"
TRANSFER = "org.bluez.obex.Transfer1"
BOOKS = {"pb", "mch", "och", "ich", "cch"}


class ObexPhonebook:
    def __init__(self, session: Dbus, timeout_s: float = 60.0) -> None:
        self.bus, self.timeout_s = session, timeout_s
        self._lock = asyncio.Lock()  # one PBAP session at a time: phones refuse a second one

    async def pull(self, address: str, book: str, max_count: int | None = None) -> str:
        if book not in BOOKS:
            raise ValueError(f"unknown phonebook {book!r}")
        async with self._lock:
            (session,) = await self.bus.call(
                DEST, "/org/bluez/obex", CLIENT, "CreateSession", "sa{sv}", [address, {"Target": Variant("s", "PBAP")}],
                timeout_s=self.timeout_s,
            )  # fmt: skip
            try:
                await self.bus.call(DEST, session, PBAP, "Select", "ss", ["int", book])
                filters = {"Format": Variant("s", "vcard30")}
                if max_count:
                    filters["MaxCount"] = Variant("q", max_count)
                transfer, props = await self.bus.call(
                    DEST, session, PBAP, "PullAll", "sa{sv}", ["", filters], timeout_s=self.timeout_s
                )
                path = Path(str(props.get("Filename", "")))
                await self._wait(transfer, path)
                text = await asyncio.to_thread(path.read_text, "utf-8", "replace")
                await asyncio.to_thread(path.unlink, missing_ok=True)
                return text
            finally:
                with contextlib.suppress(Exception):
                    await self.bus.call(DEST, "/org/bluez/obex", CLIENT, "RemoveSession", "o", [session])

    async def _wait(self, transfer: str, path: Path) -> None:
        deadline = time.monotonic() + self.timeout_s
        while time.monotonic() < deadline:
            try:
                status = await self.bus.get(DEST, transfer, TRANSFER, "Status")
            except DbusError as e:  # the transfer object is removed once it has finished
                if "UnknownObject" in e.name or "UnknownMethod" in e.name:
                    if await asyncio.to_thread(path.exists):
                        return
                    raise
                raise
            if status == "complete":
                return
            if status == "error":
                raise RuntimeError("the phone refused or aborted the transfer")
            await asyncio.sleep(0.2)
        raise TimeoutError("the phone did not send the phonebook in time (is the access prompt waiting on it?)")
