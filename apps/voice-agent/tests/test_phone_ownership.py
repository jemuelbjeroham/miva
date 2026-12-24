"""miva-wss joins only MIVA's own calls: a call the owner places or answers on the handset is theirs (no agent, no
"Am I audible?", no hang-up, no recording, nothing on the console)."""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient
from miva_config import Settings
from miva_contracts.call_audio import CALL_AUDIO_PATH, CallAudioEnd, CallAudioHello, CallAudioReady, parse_control
from miva_voice.phone.agents import SampleCallAgent
from miva_voice.phone.incoming import IncomingDesk
from miva_voice.phone.reporter import MemoryReporter
from miva_voice.phone.server import PhoneDeps, create_app
from miva_voice.phone.store import MemoryCallStore

TOKEN = "test-audio-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ASHA = "+919845000001"
SUBJECT = "call/c-0123456789ab"


def cfg() -> Settings:
    return Settings(_env_file=None, phone_audio_token=TOKEN, phone_audio={"agent": "sample", "sample_delay_s": 0})


async def fast(_):
    return None


def hello(direction="outgoing", subject=SUBJECT, **kw) -> CallAudioHello:
    return CallAudioHello(call_id="call1", subject=subject, direction=direction, number=ASHA, **kw)


class App:
    def __init__(self, store=None) -> None:
        self.c_, self.store, self.reporter, self.agents = cfg(), store or MemoryCallStore(), MemoryReporter(), []

        def agent():
            self.agents.append(SampleCallAgent(self.c_, sleep=fast))
            return self.agents[-1]

        self.app = create_app(self.c_, PhoneDeps(agent=agent, store=self.store, reporter=self.reporter))

    def first_reply(self, c: TestClient, h: CallAudioHello):
        with c.websocket_connect(CALL_AUDIO_PATH, headers=AUTH) as ws:
            ws.send_text(h.model_dump_json())
            reply = parse_control(ws.receive_text())
            if isinstance(reply, CallAudioReady):
                ws.send_text(CallAudioEnd().model_dump_json())
            return reply


def test_a_call_the_owner_places_from_the_phone_is_left_alone():
    a = App()
    with TestClient(a.app) as c:
        reply = a.first_reply(c, hello("outgoing"))
    assert isinstance(reply, CallAudioEnd) and reply.reason == "not MIVA's call"
    assert a.agents == [], "no caller agent: no 'Hello?', no 'Am I audible?', no hang-up"
    assert a.reporter.frames == [], "nothing on the console for the owner's own call"


def test_a_call_the_owner_answers_on_the_handset_is_left_alone():
    a = App()
    with TestClient(a.app) as c:
        reply = a.first_reply(c, hello("incoming"))
    assert isinstance(reply, CallAudioEnd) and a.agents == []


def test_a_call_miva_dialled_is_joined_and_again_after_a_reconnect_mid_call():
    a = App()
    with TestClient(a.app) as c:
        c.post("/phone/briefs", json={"number": ASHA}, headers=AUTH)  # dial_number leaves one before every dial
        assert isinstance(a.first_reply(c, hello("outgoing")), CallAudioReady)
        a.store.briefs.clear()  # the brief is taken when the call connects
        assert isinstance(a.first_reply(c, hello("outgoing")), CallAudioReady), "same call: still MIVA's"
        assert isinstance(a.first_reply(c, hello("outgoing", "call/c-ffffffffffff")), CallAudioEnd), "a new call"
    assert len(a.agents) == 2


def test_a_call_miva_answered_and_a_simulated_call_are_joined():
    a = App()
    asyncio.run(a.store.claim_call(SUBJECT, 60))  # the incoming desk claims it just before it answers
    with TestClient(a.app) as c:
        assert isinstance(a.first_reply(c, hello("incoming")), CallAudioReady)
        sim = hello("incoming", "call/c-5150000000aa", simulated=True)
        assert isinstance(a.first_reply(c, sim), CallAudioReady)


def test_when_the_store_cannot_say_miva_stays_off_the_call():
    class Down(MemoryCallStore):
        async def is_claimed(self, subject):
            raise ConnectionError("redis down")

    a = App(Down())
    with TestClient(a.app) as c:
        c.post("/phone/briefs", json={"number": ASHA}, headers=AUTH)
        assert isinstance(a.first_reply(c, hello("outgoing")), CallAudioEnd)
    assert a.agents == []


# ----------------------------------------------------------------------------------------------- incoming desk
def ringing(subject="call/c-aaaaaaaaaaaa"):
    from datetime import UTC, datetime

    from miva_contracts.events import CloudEvent

    return CloudEvent(id="e-1", source="/miva/phone-edge", type="com.miva.call.incoming.v1", subject=subject,
                      time=datetime.now(UTC), seq=1, data={"line": "call1", "number": ASHA})  # fmt: skip


class Box:
    def __init__(self, log: list) -> None:
        self.log = log

    async def call_raw(self, call):
        self.log.append(("answer", call.args))
        return {"ok": True}

    async def aclose(self):
        pass


async def run_desk(claim) -> tuple[list, IncomingDesk]:
    log: list = []

    async def feed():
        yield ringing()
        await asyncio.sleep(0.05)

    async def claiming(subject):
        log.append(("claim", subject))
        await claim(subject)

    desk = IncomingDesk(feed, lambda _s: Box(log), answer_after_s=0, sleep=fast, claim=claiming)
    await desk.run()
    return log, desk


async def test_the_incoming_desk_claims_a_call_before_it_answers_it():
    store = MemoryCallStore()
    log, desk = await run_desk(lambda s: store.claim_call(s, 60))
    assert [k for k, _ in log] == ["claim", "answer"], "claimed first: its audio is then joined as MIVA's"
    assert await store.is_claimed("call/c-aaaaaaaaaaaa") and desk.answered == ["call/c-aaaaaaaaaaaa"]


async def test_a_call_the_desk_cannot_claim_is_left_ringing_for_the_owner():
    async def broken(_s):
        raise ConnectionError("redis down")

    log, desk = await run_desk(broken)
    assert [k for k, _ in log] == ["claim"] and desk.left_ringing == ["call/c-aaaaaaaaaaaa"]
