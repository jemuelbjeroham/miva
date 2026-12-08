"""Calls through PipeWire's Telephony service (WirePlumber, session bus `org.pipewire.Telephony`).

PipeWire's native Bluetooth backend plays the hands-free role for the paired phone. Each connected phone is an
audio gateway object (`/org/pipewire/Telephony/agN`) with Dial / HangupAll, and each call is a child object
(`.../agN/callM`, interface Call1: Answer, Hangup; LineIdentification, Name, State, Multiparty). Holding is the
gateway's SwapCalls (AT+CHLD=2) and HoldAndAnswer. The oFono-compatible interfaces carry the same data.
oFono itself must NOT be installed: it would take the hands-free profile away from PipeWire.
"""

from __future__ import annotations

import asyncio
import time

from miva_contracts.phone import PhoneCall

from .dbus import Dbus

DEST = "org.pipewire.Telephony"
ROOT = "/org/pipewire/Telephony"
GATEWAY = "org.pipewire.Telephony.AudioGateway1"
TRANSPORT = "org.pipewire.Telephony.AudioGatewayTransport1"
_STATES = {"dialing", "alerting", "active", "held", "incoming", "waiting", "disconnected"}


CALL = "org.pipewire.Telephony.Call1"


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
        for path, ifaces in sorted((await self._objects()).items()):
            found = _call_iface(ifaces)
            if found is None:
                continue
            props = found[1]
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
        await self.bus.call(DEST, gw, GATEWAY, "Dial", "s", [number])
        deadline = time.monotonic() + self.dial_wait_s
        while time.monotonic() < deadline:
            new = [c for c in await self.calls() if c.id not in before]
            if new:
                return new[0]
            await asyncio.sleep(0.25)
        return None

    async def _call(self, call_id: str) -> tuple[str, str]:
        for path, ifaces in (await self._objects()).items():
            if path.rsplit("/", 1)[-1] == call_id and (found := _call_iface(ifaces)):
                return path, found[0]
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
