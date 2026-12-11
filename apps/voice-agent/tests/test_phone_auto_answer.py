"""The owner's auto-answer switch: on, MIVA answers incoming calls; off, they are left ringing. Code decides, at the
moment it would answer; the switch survives a restart (the store) and the configured value is only its default.
No model."""

import asyncio

from fastapi.testclient import TestClient
from miva_contracts.call_audio import AutoAnswerChange, AutoAnswerState
from miva_voice.phone.auto_answer import AutoAnswerSwitch
from miva_voice.phone.incoming import IncomingDesk
from miva_voice.phone.server import PhoneDeps, create_app
from miva_voice.phone.store import MemoryCallStore

from .test_phone_wss import AUTH, call_ev, cfg


async def test_the_switch_starts_at_the_configured_default_and_keeps_the_owners_choice():
    store = MemoryCallStore()
    switch = AutoAnswerSwitch(store, default=True)
    assert (await switch.state()) == AutoAnswerState(enabled=True), "nobody flipped it yet: the config's default"
    st = await switch.set(AutoAnswerChange(enabled=False, by="asha"))
    assert not st.enabled and st.by == "asha" and st.at is not None
    assert not await AutoAnswerSwitch(store, default=True).enabled(), "a restart keeps the owner's choice"


async def test_an_unreachable_store_falls_back_to_the_last_known_state():
    class Flaky(MemoryCallStore):
        down = False

        async def get_auto_answer(self):
            if self.down:
                raise ConnectionError("redis")
            return await super().get_auto_answer()

    store = Flaky()
    switch = AutoAnswerSwitch(store, default=True)
    await switch.set(AutoAnswerChange(enabled=False, by="asha"))
    store.down = True
    assert not await switch.enabled(), "off stays off while Redis is down"


async def test_with_auto_answer_off_a_ringing_call_is_left_for_the_owner():
    calls, switch = [], iter([False, True])  # off for the first call (checked as it would answer), then on again

    class Box:
        async def call_raw(self, call):
            calls.append(call.name)
            return {"ok": True}

        async def aclose(self):
            pass

    async def feed():
        yield call_ev("call.incoming")
        await asyncio.sleep(0.03)
        yield call_ev("call.incoming", "call/c-bbbbbbbbbbbb")
        await asyncio.sleep(0.05)

    async def ring(_s):
        await asyncio.sleep(0.01)

    async def enabled():
        return next(switch)

    desk = IncomingDesk(feed, lambda _scope: Box(), answer_after_s=1.5, sleep=ring, enabled=enabled)
    await desk.run()
    assert desk.left_ringing == ["call/c-aaaaaaaaaaaa"], "off: left ringing, never answered"
    assert desk.answered == ["call/c-bbbbbbbbbbbb"] and calls == ["answer_incoming_call"], "back on: answered"


def test_miva_wss_serves_the_switch_behind_its_bearer():
    store = MemoryCallStore()
    app = create_app(cfg(agent="sample", auto_answer=False), PhoneDeps(agent=lambda: None, store=store))
    with TestClient(app) as c:
        assert c.get("/phone/controls/auto-answer", headers=AUTH).json()["enabled"] is False, "config default"
        r = c.post("/phone/controls/auto-answer", json={"enabled": True, "by": "asha"}, headers=AUTH).json()
        assert r["enabled"] and r["by"] == "asha" and store.auto_answer.enabled
        assert c.get("/phone/controls/auto-answer", headers=AUTH).json()["by"] == "asha"
        assert c.get("/phone/controls/auto-answer").status_code == 401
        assert c.post("/phone/controls/auto-answer", json={"enabled": False}).status_code == 401
    assert store.auto_answer.enabled, "an unauthorised flip changed nothing"
