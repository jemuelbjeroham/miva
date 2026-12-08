"""Calls through PipeWire's Telephony service (WirePlumber, session bus `org.pipewire.Telephony`).

PipeWire's native Bluetooth backend plays the hands-free role for the paired phone. Each connected phone is an
audio gateway object (`/org/pipewire/Telephony/agN`) with Dial / HangupAll, and each call is a child object
(`.../agN/callM`, interface Call1: Answer, Hangup; LineIdentification, Name, State, Multiparty). Holding is the
gateway's SwapCalls (AT+CHLD=2) and HoldAndAnswer. The oFono-compatible interfaces carry the same data.
oFono itself must NOT be installed: it would take the hands-free profile away from PipeWire.

Calls are listed with the gateway's `org.ofono.VoiceCallManager.GetCalls`. PipeWire 1.4.2 creates each call object
(Dial returns its path, CallAdded / InterfacesAdded fire) but does NOT include it in the root ObjectManager's
GetManagedObjects, which only ever lists `agN`: reading calls from there alone sees no call at all (2026-12-09).
Calls found there are still merged in, in case a later PipeWire lists them.
"""

from __future__ import annotations

import asyncio
import time

from miva_contracts.phone import PhoneCall

from .dbus import Dbus, DbusError

DEST = "org.pipewire.Telephony"
ROOT = "/org/pipewire/Telephony"
GATEWAY = "org.pipewire.Telephony.AudioGateway1"
TRANSPORT = "org.pipewire.Telephony.AudioGatewayTransport1"
_STATES = {"dialing", "alerting", "active", "held", "incoming", "waiting", "disconnected"}


CALL = "org.pipewire.Telephony.Call1"
CALL_MANAGER = "org.ofono.VoiceCallManager"  # on each gateway object: GetCalls, CallAdded / CallRemoved


def _call_iface(ifaces: dict[str, dict]) -> tuple[str, dict] | None:
    for name, props in ifaces.items():
        if name == CALL or name == "org.ofono.VoiceCall":
            return name, props
    return None


class PipeWireTelephony:
    def __init__(self, session: Dbus, dial_wait_s: float = 8.0) -> None:
        self.bus, self.dial_wait_s = session, dial_wait_s

    async def _objects(self) -> dict[str, dict[str, dict]]:
        return await self.bus.objects(DEST, ROOT)

    async def gateway(self) -> str | None:
        objs = await self._objects()
        return next((p for p, ifaces in sorted(objs.items()) if GATEWAY in ifaces), None)

    async def _call_props(self) -> dict[str, dict]:
        """Every call's object path -> its properties: each gateway's GetCalls, plus any call object listed."""
        objs = await self._objects()
        found = {path: f[1] for path, ifaces in objs.items() if (f := _call_iface(ifaces))}
        for gw in sorted(p for p, ifaces in objs.items() if GATEWAY in ifaces):
            try:
                listed = (await self.bus.call(DEST, gw, CALL_MANAGER, "GetCalls") or [{}])[0]
            except DbusError:
                continue  # a gateway without the call manager: only listed objects then
            items = listed.items() if isinstance(listed, dict) else listed  # a{oa{sv}}: dict, or pairs
            for path, props in items:
                found[str(path)] = {**found.get(str(path), {}), **dict(props)}
        return found

    async def audio_link(self) -> str | None:
        return (await self.transport())[0]

    async def transport(self) -> tuple[str | None, int | None]:
        for ifaces in (await self._objects()).values():
            if TRANSPORT in ifaces:
                t = ifaces[TRANSPORT]
                codec = t.get("Codec")
                return (str(t.get("State") or "") or None, int(codec) if codec is not None else None)
        return None, None

    async def calls(self) -> list[PhoneCall]:
        out = []
        for path, props in sorted((await self._call_props()).items()):
            state = str(props.get("State") or "unknown")
            out.append(
                PhoneCall(
                    id=path.rsplit("/", 1)[-1],
                    number=props.get("LineIdentification") or None,
                    name=props.get("Name") or None,
                    state=state if state in _STATES else "unknown",  # type: ignore[arg-type]
                    incoming=state in {"incoming", "waiting"},
                    multiparty=bool(props.get("Multiparty")),
                )
            )
        return out

    async def dial(self, number: str) -> PhoneCall | None:
        gw = await self.gateway()
        if gw is None:
            raise RuntimeError("no phone connected for calls")
        before = {c.id for c in await self.calls()}
        reply = await self.bus.call(DEST, gw, GATEWAY, "Dial", "s", [number])
        made = str(reply[0]).rsplit("/", 1)[-1] if reply and reply[0] else None  # Dial returns the call's path
        deadline = time.monotonic() + self.dial_wait_s
        while time.monotonic() < deadline:
            calls = await self.calls()
            new = [c for c in calls if c.id == made] or [c for c in calls if made is None and c.id not in before]
            if new:
                return new[0]
            await asyncio.sleep(0.25)
        return None

    async def _call(self, call_id: str) -> tuple[str, str]:
        for path in await self._call_props():
            if path.rsplit("/", 1)[-1] == call_id:
                return path, CALL  # every PipeWire call object has Call1 (Answer, Hangup)
        raise LookupError(f"no call {call_id}")

    async def _gateway_call(self, member: str) -> None:
        gw = await self.gateway()
        if gw is None:
            raise RuntimeError("no phone connected for calls")
        await self.bus.call(DEST, gw, GATEWAY, member)

    async def answer(self, call_id: str) -> None:
        path, iface = await self._call(call_id)
        await self.bus.call(DEST, path, iface, "Answer")

    async def hangup(self, call_id: str) -> None:
        path, iface = await self._call(call_id)
        await self.bus.call(DEST, path, iface, "Hangup")

    async def hangup_all(self) -> None:
        await self._gateway_call("HangupAll")

    async def hold_and_answer(self) -> None:
        await self._gateway_call("HoldAndAnswer")

    async def swap(self) -> None:
        await self._gateway_call("SwapCalls")

    async def send_tones(self, tones: str) -> None:
        gw = await self.gateway()
        if gw is None:
            raise RuntimeError("no phone connected for calls")
        await self.bus.call(DEST, gw, GATEWAY, "SendTones", "s", [tones])
