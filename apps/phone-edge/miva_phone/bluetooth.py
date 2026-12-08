"""The paired phone through BlueZ (system bus `org.bluez`): which phone, is it connected, connect / disconnect.

The phone is the paired device that offers the Handsfree Audio Gateway profile (it can carry calls), optionally
picked by name (`phone_edge.phone_name`). Pairing itself is a one-off, done by hand with bluetoothctl.
"""

from __future__ import annotations

from .dbus import Dbus
from .interfaces import PhoneDevice

DEST = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
HFP_GATEWAY = "0000111f-0000-1000-8000-00805f9b34fb"


class BluezBluetooth:
    def __init__(self, system: Dbus, phone_name: str | None = None, connect_timeout_s: float = 30.0) -> None:
        self.bus, self.phone_name, self.connect_timeout_s = system, phone_name, connect_timeout_s

    async def adapter_powered(self) -> bool:
        objs = await self.bus.objects(DEST, "/")
        return any(bool(i[ADAPTER].get("Powered")) for i in objs.values() if ADAPTER in i)

    async def phone(self) -> PhoneDevice | None:
        objs = await self.bus.objects(DEST, "/")
        phones = []
        for path, ifaces in sorted(objs.items()):
            d = ifaces.get(DEVICE)
            if not d or not d.get("Paired") or HFP_GATEWAY not in [u.lower() for u in d.get("UUIDs", [])]:
                continue
            name = str(d.get("Alias") or d.get("Name") or d.get("Address"))
            if self.phone_name and self.phone_name.casefold() not in name.casefold():
                continue
            phones.append(PhoneDevice(path, str(d.get("Address")), name, bool(d.get("Connected"))))
        return next((p for p in phones if p.connected), phones[0] if phones else None)

    async def connect(self, phone: PhoneDevice) -> None:
        await self.bus.call(DEST, phone.path, DEVICE, "Connect", timeout_s=self.connect_timeout_s)

    async def disconnect(self, phone: PhoneDevice) -> None:
        await self.bus.call(DEST, phone.path, DEVICE, "Disconnect", timeout_s=self.connect_timeout_s)
