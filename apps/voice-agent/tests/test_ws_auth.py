"""Console sockets need a ticket the backend signed for the signed-in user: who talks and on which console come
from it, never from a frame. Guardrail tests: never skip or weaken them."""

import json

from fastapi.testclient import TestClient
from miva_auth.tokens import sign, signing_key
from miva_config import Settings
from miva_contracts.auth import Principal
from miva_voice.main import create_app
from starlette.websockets import WebSocketDisconnect

USER = Principal(user_id="USR-1", username="jdoe", display_name="Jane Doe", role="sre")


def _settings() -> Settings:
    return Settings(_env_file=None, auth_secret="test-secret-for-tickets")


class App:
    def __init__(self, seen):
        self.seen = seen

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None

    async def console(self, session_id, console, seat, transport, principal=None):
        self.seen.update(console=console, seat=seat, principal=principal)
        await transport.send_text(json.dumps({"type": "state", "state": "listening"}))


def _ticket(console="sre", typ="ws", secret="test-secret-for-tickets"):
    key, _ = signing_key(secret)
    return sign({"user": USER.model_dump(), "console": console}, key, typ=typ, ttl_s=60)


def test_a_ticket_opens_the_socket_as_its_user_and_console(monkeypatch):
    monkeypatch.setattr("miva_voice.main.settings", _settings)
    seen: dict = {}
    with TestClient(create_app(lambda: App(seen))) as c:
        with c.websocket_connect(f"/voice/s1?ticket={_ticket()}") as ws:
            ws.send_text(json.dumps({"type": "context", "console": "operator"}))  # a frame can't pick the console
            assert ws.receive_json()["state"] == "listening"
    assert seen["console"] == "sre" and seen["seat"] == "Jane Doe (jdoe)" and seen["principal"].role == "sre"


def test_no_ticket_a_forged_one_or_a_reused_one_is_refused(monkeypatch):
    monkeypatch.setattr("miva_voice.main.settings", _settings)
    seen: dict = {}
    with TestClient(create_app(lambda: App(seen))) as c:
        for bad in ("", _ticket(secret="someone-else"), _ticket(typ="act_as")):
            try:
                with c.websocket_connect(f"/voice/s1?ticket={bad}") as ws:
                    ws.receive_json()
                raise AssertionError("the socket opened")
            except WebSocketDisconnect as e:
                assert e.code == 4401
        t = _ticket()
        with c.websocket_connect(f"/voice/s1?ticket={t}") as ws:
            ws.send_text(json.dumps({"type": "context", "console": "sre"}))
            ws.receive_json()
        try:
            with c.websocket_connect(f"/voice/s2?ticket={t}") as ws:
                ws.receive_json()
            raise AssertionError("a ticket was used twice")
        except WebSocketDisconnect as e:
            assert e.code == 4401
