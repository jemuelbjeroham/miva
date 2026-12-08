"""PipeWireTelephony against a D-Bus that behaves like PipeWire 1.4.2 on the phone edge VM (2026-12-09):
GetManagedObjects lists only the gateway `ag1`, never its calls; the gateway's VoiceCallManager.GetCalls lists them;
Dial returns the new call's path. Numbers are fictional."""

from miva_phone.dbus import DbusError
from miva_phone.telephony import CALL, CALL_MANAGER, DEST, GATEWAY, TRANSPORT, PipeWireTelephony

AG = "/org/pipewire/Telephony/ag1"


class PipeWire142:
    def __init__(self, *, has_manager: bool = True) -> None:
        self.calls: dict[str, dict] = {}
        self.sent: list[tuple[str, str, str]] = []
        self.has_manager = has_manager
        self.link = "idle"

    async def objects(self, dest: str, path: str = "/") -> dict:
        assert dest == DEST
        return {AG: {GATEWAY: {"Address": "XX"}, TRANSPORT: {"Codec": 1, "State": self.link, "RejectSCO": False}}}

    async def call(self, dest, path, iface, member, signature="", body=None, *, timeout_s=None) -> list:
        self.sent.append((path, iface, member))
        if (iface, member) == (CALL_MANAGER, "GetCalls"):
            if not self.has_manager:
                raise DbusError("org.freedesktop.DBus.Error.UnknownInterface")
            return [{p: dict(v) for p, v in self.calls.items()}]
        if (iface, member) == (GATEWAY, "Dial"):
            p = f"{AG}/call{len(self.calls) + 1}"
            self.calls[p] = {"LineIdentification": body[0], "IncomingLine": "", "Name": "", "Multiparty": False,
                             "State": "dialing"}  # fmt: skip
            self.link = "active"
            return [p]
        if (iface, member) == (GATEWAY, "HangupAll"):
            self.calls.clear()
            self.link = "idle"
            return []
        if (iface, member) == (CALL, "Hangup"):
            self.calls.pop(path)
            return []
        raise AssertionError(f"unexpected {iface}.{member}")


async def test_calls_come_from_getcalls_when_the_object_manager_does_not_list_them():
    bus = PipeWire142()
    tel = PipeWireTelephony(bus, dial_wait_s=0.5)  # type: ignore[arg-type]
    call = await tel.dial("121")
    assert call is not None and (call.id, call.number, call.state) == ("call1", "121", "dialing")
    bus.calls[f"{AG}/call1"]["State"] = "active"
    assert [(c.id, c.state) for c in await tel.calls()] == [("call1", "active")]
    assert await tel.audio_link() == "active"


async def test_a_single_call_is_hung_up_on_its_own_call1_object():
    bus = PipeWire142()
    tel = PipeWireTelephony(bus, dial_wait_s=0.5)  # type: ignore[arg-type]
    await tel.dial("+919845000001")
    await tel.hangup("call1")
    assert (f"{AG}/call1", CALL, "Hangup") in bus.sent and await tel.calls() == []


async def test_hangup_all_goes_to_the_gateway():
    bus = PipeWire142()
    tel = PipeWireTelephony(bus, dial_wait_s=0.5)  # type: ignore[arg-type]
    await tel.dial("121")
    await tel.hangup_all()
    assert (AG, GATEWAY, "HangupAll") in bus.sent and await tel.calls() == [] and await tel.audio_link() == "idle"


async def test_a_gateway_without_the_call_manager_is_not_an_error():
    tel = PipeWireTelephony(PipeWire142(has_manager=False))  # type: ignore[arg-type]
    assert await tel.calls() == []
