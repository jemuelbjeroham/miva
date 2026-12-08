"""A thin asyncio D-Bus client (dbus-fast, raw messages, no introspection): call a method, read a property, list
an object manager's objects. Variants are unwrapped into plain Python values. Every call has a timeout."""

from __future__ import annotations

import asyncio
from typing import Any

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus

from .errors import DbusError

PROPS = "org.freedesktop.DBus.Properties"
OBJECTS = "org.freedesktop.DBus.ObjectManager"


def unwrap(v: Any) -> Any:
    if isinstance(v, Variant):
        return unwrap(v.value)
    if isinstance(v, dict):
        return {k: unwrap(x) for k, x in v.items()}
    if isinstance(v, list):
        return [unwrap(x) for x in v]
    return v


class Dbus:
    def __init__(self, bus: MessageBus, timeout_s: float = 15.0) -> None:
        self.bus, self.timeout_s = bus, timeout_s

    @classmethod
    async def connect(cls, kind: BusType, timeout_s: float = 15.0) -> Dbus:
        return cls(await MessageBus(bus_type=kind).connect(), timeout_s)

    async def call(
        self,
        dest: str,
        path: str,
        iface: str,
        member: str,
        signature: str = "",
        body: list | None = None,
        *,
        timeout_s: float | None = None,
    ) -> list:
        msg = Message(destination=dest, path=path, interface=iface, member=member, signature=signature,
                      body=body or [])  # fmt: skip
        reply = await asyncio.wait_for(self.bus.call(msg), timeout_s or self.timeout_s)
        if reply is None:
            return []
        if reply.message_type == MessageType.ERROR:
            raise DbusError(reply.error_name or "error", str(reply.body[0]) if reply.body else "")
        return unwrap(reply.body)

    async def get(self, dest: str, path: str, iface: str, prop: str) -> Any:
        return (await self.call(dest, path, PROPS, "Get", "ss", [iface, prop]))[0]

    async def objects(self, dest: str, path: str = "/") -> dict[str, dict[str, dict[str, Any]]]:
        return (await self.call(dest, path, OBJECTS, "GetManagedObjects"))[0]

    def disconnect(self) -> None:
        self.bus.disconnect()
