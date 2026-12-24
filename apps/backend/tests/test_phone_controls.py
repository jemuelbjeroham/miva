"""The SRE console's phone controls: the Bluetooth link through the MCP server's internal route (a person's own
control, as the signed-in user) and MIVA's auto-answer switch on miva-wss; a part that cannot be reached is shown as
such, never as a wrong state; and who may see and use them."""

import json

import httpx
from fastapi.testclient import TestClient
from miva_backend.main import create_app
from miva_backend.phone_calls.controls import PhoneControlsDesk
from miva_config import Settings


def desk(mcp_handler, wss_handler) -> PhoneControlsDesk:
    return PhoneControlsDesk(
        Settings(_env_file=None),
        mcp=httpx.AsyncClient(base_url="http://mcp", transport=httpx.MockTransport(mcp_handler)),
        wss=httpx.AsyncClient(base_url="http://wss", transport=httpx.MockTransport(wss_handler)),
    )


class Phone:
    """The MCP internal route and miva-wss, faked: a phone that connects and disconnects, and the switch."""

    def __init__(self):
        self.connected, self.auto, self.seen = True, {"enabled": True, "by": None, "at": None}, []

    def mcp(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        self.seen.append((req.url.path, body["tool"], body["by"]))
        if body["tool"] in ("connect_bluetooth", "disconnect_bluetooth"):
            self.connected = body["tool"] == "connect_bluetooth"
        bt = {"paired": True, "connected": self.connected, "phone_name": "Pixel 9" if self.connected else None,
              "telephony": self.connected}  # fmt: skip
        out = {"adapter_powered": True, "bluetooth": bt} if body["tool"] == "phone_status" else bt
        return httpx.Response(200, json={"ok": True, "tool": body["tool"], "output": out, "status": "done"})

    def wss(self, req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            self.auto = {**json.loads(req.content), "at": "2026-12-11T10:00:00Z"}
        return httpx.Response(200, json=self.auto)


async def test_the_controls_show_the_link_and_the_switch_and_act_as_the_signed_in_user():
    phone = Phone()
    d = desk(phone.mcp, phone.wss)
    st = await d.state("asha")
    assert st.bluetooth.connected and st.bluetooth.phone_name == "Pixel 9" and st.auto_answer.enabled
    st = await d.bluetooth("disconnect", "asha")
    assert not st.bluetooth.connected and st.detail == "disconnected"
    assert ("/internal/phone/controls", "disconnect_bluetooth", "asha") in phone.seen
    st = await d.set_auto_answer(False, "asha")
    assert not st.auto_answer.enabled and st.auto_answer.by == "asha" and st.detail == "auto-answer off"


async def test_an_unreachable_part_is_reported_never_guessed():
    def down(_req):
        raise httpx.ConnectError("down")

    phone = Phone()
    st = await desk(down, phone.wss).state("asha")
    assert st.bluetooth is None and "unreachable" in st.bluetooth_error and st.auto_answer.enabled
    st = await desk(phone.mcp, lambda _r: httpx.Response(401)).state("asha")
    assert st.auto_answer is None and "401" in st.auto_answer_error and st.bluetooth.connected
    st = await desk(lambda _r: httpx.Response(200, json={"ok": False, "tool": "connect_bluetooth",
                                                         "error": "the phone is out of range"}), phone.wss
                    ).bluetooth("connect", "asha")  # fmt: skip
    assert st.detail == "connect failed: the phone is out of range"


def test_backend_routes_pass_the_session_user_not_a_body(make_backend):
    phone = Phone()

    with TestClient(create_app(lambda: make_backend(phone_controls=desk(phone.mcp, phone.wss)),
                               observability=False)) as c:  # fmt: skip
        assert c.get("/phone/controls").json()["bluetooth"]["phone_name"] == "Pixel 9"
        r = c.post("/phone/controls/bluetooth", json={"action": "disconnect"}).json()
        assert r["bluetooth"]["connected"] is False
        r = c.post("/phone/controls/auto-answer", json={"enabled": False}).json()
        assert r["auto_answer"]["enabled"] is False
        assert c.post("/phone/controls/auto-answer", json={"enabled": False, "by": "mallory"}).status_code == 422
        assert c.post("/phone/controls/bluetooth", json={"action": "dial"}).status_code == 422
    assert all(by != "mallory" for _, _, by in phone.seen) and phone.auto["by"] != "mallory"


def test_who_may_see_and_use_the_phone_controls():
    from miva_backend.auth.middleware import permission_for

    assert permission_for("GET", "/phone/controls") == "sre.view"
    assert permission_for("POST", "/phone/controls/bluetooth") == "sre.act"
    assert permission_for("POST", "/phone/controls/auto-answer") == "sre.act"


async def test_a_connection_miva_wss_already_closed_is_retried_once_not_shown_as_auto_answer_off():
    phone, drops = Phone(), {"n": 1}

    def wss(req: httpx.Request) -> httpx.Response:
        if drops["n"]:  # e.g. miva-wss restarted: the pooled connection is dead
            drops["n"] -= 1
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        return phone.wss(req)

    st = await desk(phone.mcp, wss).state("asha")
    assert st.auto_answer is not None and st.auto_answer.enabled and st.auto_answer_error is None

    def always(_req):
        raise httpx.RemoteProtocolError("Server disconnected without sending a response.")

    st = await desk(phone.mcp, always).state("asha")
    assert st.auto_answer is None and "RemoteProtocolError" in st.auto_answer_error, "twice: reported, not guessed"
