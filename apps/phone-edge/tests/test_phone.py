"""miva_phone: the tools over fakes (no D-Bus). Numbers and names are fictional."""

from __future__ import annotations

import asyncio
import os
import stat

import pytest
from fastapi.testclient import TestClient
from miva_config import Settings
from miva_config.config import PhoneEdgeSettings
from miva_contracts.phone import indian_dialable, mask, normalise_number
from miva_phone import vcard
from miva_phone.application import PhoneApplication
from miva_phone.contacts import ContactBook
from miva_phone.desk import PhoneDesk
from miva_phone.errors import DbusError, PhoneError
from miva_phone.main import create_app
from miva_phone.testing import PHONEBOOK_VCF, FakeBluetooth, FakePhonebook, FakeTelephony

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def make_desk(tmp_path, tel=None, bt=None, pb=None, **cfg) -> tuple[PhoneDesk, FakeTelephony, FakeBluetooth, Clock]:
    tel = tel or FakeTelephony()
    bt = bt or FakeBluetooth(telephony=tel)
    clock = Clock()
    pe = PhoneEdgeSettings(data_dir=tmp_path, connect_wait_s=0.0, action_settle_s=0.0, **cfg)
    desk = PhoneDesk(tel, bt, pb or FakePhonebook(), ContactBook(tmp_path / "contacts.json"), pe, clock=clock)
    return desk, tel, bt, clock


# ---- the Indian-number rule ---------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw,dial",
    [
        ("+91 98450 01234", "+919845001234"),
        ("+91-80-4000-1234", "+918040001234"),
        ("1800 123 4567", "18001234567"),
        ("+91 1800 123 456", "1800123456"),
        ("01800-123-4567", "18001234567"),
        ("121", "121"),
        ("198", "198"),
        ("1909", "1909"),
        ("12345", "12345"),
    ],
)
def test_indian_and_toll_free_numbers_are_dialable(raw, dial):
    assert indian_dialable(raw) == dial


@pytest.mark.parametrize(
    "raw",
    [
        "9845001234",
        "+4915123456789",
        "+91 98450",
        "+9109845001234",
        "1860 123 4567",
        "*#06#",
        "12",
        "123456",
        "+91 121",
        "18001",
        "*121#",
    ],
)
def test_other_numbers_are_refused(raw):
    assert indian_dialable(raw) is None


@pytest.mark.parametrize(
    "code",
    [
        "100",
        "101",
        "102",
        "104",
        "108",
        "1070",
        "1073",
        "1077",
        "1078",
        "1091",
        "1098",
        "112",
        "181",
        "1930",
        "14567",
        "1 1 2",
        "10-8",
    ],
)
def test_emergency_and_helpline_numbers_are_never_dialable(code):
    assert indian_dialable(code) is None


def test_normalise_and_mask():
    assert normalise_number("98450 01234") == normalise_number("09845001234") == "+919845001234"
    assert normalise_number("0091 98450 01234") == "+919845001234"
    assert mask("+919845001234") == "+91…234" and mask(None) == "-"


# ---- vCards -------------------------------------------------------------------------------------------------------
def test_phonebook_vcards_parse_into_contacts():
    contacts = {c.name: c for c in vcard.contacts(PHONEBOOK_VCF)}
    assert "No Number" not in contacts, "a contact without a number is skipped"
    asha = contacts["Asha Rao"]
    assert [(n.number, n.label) for n in asha.numbers] == [("+919845001234", "mobile"), ("+918040001234", "work")]
    assert contacts["Ravi Menon"].numbers[0].number == "+919845002345", "vCard 2.1 N + quoted-printable"
    assert contacts["Bank Helpline"].numbers[0].number == "18001234567"


def test_call_history_is_newest_first_with_kinds():
    from miva_phone.testing.fakes import MISSED_VCF

    missed = vcard.history(MISSED_VCF, "missed")
    assert [e.number for e in missed] == ["+919845009999", "+919845001234"]
    assert all(e.kind == "missed" for e in missed) and missed[0].name is None and missed[1].name == "Asha Rao"


# ---- contacts cache -----------------------------------------------------------------------------------------------
def test_contact_cache_is_owner_only_and_reloads(tmp_path):
    book = ContactBook(tmp_path / "c" / "contacts.json")
    book.replace(vcard.contacts(PHONEBOOK_VCF))
    assert stat.S_IMODE(os.stat(book.path).st_mode) == 0o600
    again = ContactBook(book.path).load()
    assert len(again.contacts) == 5 and again.refreshed_at == book.refreshed_at


def test_name_lookup_exact_then_prefix_then_close(tmp_path):
    book = ContactBook(tmp_path / "contacts.json")
    book.replace(vcard.contacts(PHONEBOOK_VCF))
    assert [c.name for c in book.find("asha rao")] == ["Asha Rao"]
    assert [c.name for c in book.find("Ravi")] == ["Ravi Kumar", "Ravi Menon"]
    assert [c.name for c in book.find("asha")] == ["Asha Rao"]
    assert [c.name for c in book.find("Asha Raoo")] == ["Asha Rao"]
    assert book.find("nobody here") == [] and book.find("  ") == []


# ---- the desk -----------------------------------------------------------------------------------------------------
async def test_dial_number_dials_indian_numbers_only(tmp_path):
    desk, tel, _, _ = make_desk(tmp_path)
    out = await desk.dial_number("+91 98450 01234")
    assert out.number == "+919845001234" and out.call and out.call.state == "dialing"
    assert tel.dialled == ["+919845001234"]
    with pytest.raises(PhoneError) as e:
        await desk.dial_number("+49 1512 3456789")
    assert e.value.status == 422 and tel.dialled == ["+919845001234"]


async def test_one_call_at_a_time_and_dials_spaced_out(tmp_path):
    desk, tel, _, clock = make_desk(tmp_path, dial_min_interval_s=5.0)
    await desk.dial_number("+919845001234")
    with pytest.raises(PhoneError) as busy:
        await desk.dial_number("+919845002345")
    assert busy.value.status == 409
    await desk.hang_up_all()
    with pytest.raises(PhoneError) as fast:
        await desk.dial_number("+919845002345")
    assert fast.value.status == 429
    clock.t += 6
    await desk.dial_number("+919845002345")
    assert tel.dialled == ["+919845001234", "+919845002345"] and tel.hangups == 1


async def test_dial_needs_the_phone_and_reports_refusals(tmp_path):
    desk, _, _, _ = make_desk(tmp_path, tel=FakeTelephony(connected=False))
    with pytest.raises(PhoneError) as e:
        await desk.dial_number("+919845001234")
    assert e.value.status == 503
    desk, _, _, _ = make_desk(tmp_path, tel=FakeTelephony(refuse=DbusError("org.ofono.Error.Failed", "no signal")))
    with pytest.raises(PhoneError) as e:
        await desk.dial_number("+919845001234")
    assert e.value.status == 502 and "no signal" in e.value.detail
    desk, _, _, _ = make_desk(tmp_path, tel=FakeTelephony(appears=False))
    out = await desk.dial_number("+919845001234")
    assert out.call is None, "dialled, but the call had not appeared yet"


async def test_dial_contact_resolves_one_contact_and_its_number(tmp_path):
    desk, tel, _, clock = make_desk(tmp_path)
    out = await desk.dial_contact("asha")
    assert (out.name, out.number, out.call.name) == ("Asha Rao", "+919845001234", "Asha Rao")
    await desk.hang_up_all()
    clock.t += 10
    out = await desk.dial_contact("Asha Rao", label="work")
    assert out.number == "+918040001234"
    await desk.hang_up_all()
    clock.t += 10
    with pytest.raises(PhoneError) as many:
        await desk.dial_contact("ravi")
    assert many.value.status == 409 and many.value.extra["candidates"] == ["Ravi Kumar", "Ravi Menon"]
    with pytest.raises(PhoneError) as foreign:
        await desk.dial_contact("Lena")
    assert foreign.value.status == 422
    with pytest.raises(PhoneError) as none:
        await desk.dial_contact("Zed")
    assert none.value.status == 404
    assert len(tel.dialled) == 2


async def test_contacts_are_pulled_on_first_lookup_and_on_refresh(tmp_path):
    pb = FakePhonebook()
    desk, _, _, _ = make_desk(tmp_path, pb=pb)
    match = await desk.get_number("asha")
    assert [n.number for n in match.contacts[0].numbers] == ["+919845001234", "+918040001234"]
    await desk.get_number("ravi kumar")
    assert pb.pulls == [("pb", None)], "pulled once, then served from the cache"
    out = await desk.refresh_contacts()
    assert (out.contacts, out.numbers) == (5, 6) and len(pb.pulls) == 2


async def test_history_tools(tmp_path):
    desk, _, _, _ = make_desk(tmp_path)
    missed = await desk.missed_calls(limit=1)
    assert [e.number for e in missed] == ["+919845009999"]
    last = await desk.last_called()
    assert last and (last.name, last.number, last.kind) == ("Bank Helpline", "18001234567", "dialed")


async def test_phonebook_needs_a_connected_phone_and_maps_failures(tmp_path):
    desk, _, _, _ = make_desk(tmp_path, bt=FakeBluetooth(connected=False))
    with pytest.raises(PhoneError) as e:
        await desk.refresh_contacts()
    assert e.value.status == 503
    desk, _, _, _ = make_desk(tmp_path, pb=FakePhonebook(error=TimeoutError()))
    with pytest.raises(PhoneError) as e:
        await desk.missed_calls()
    assert e.value.status == 504 and "allow contact access" in e.value.detail


async def test_connect_and_disconnect(tmp_path):
    tel = FakeTelephony(connected=False)
    bt = FakeBluetooth(connected=False, telephony=tel)
    desk, _, _, _ = make_desk(tmp_path, tel=tel, bt=bt)
    state = await desk.connect()
    assert state.connected and state.telephony and bt.actions == ["connect"]
    await desk.connect()
    assert bt.actions == ["connect"], "already connected: nothing to do"
    state = await desk.disconnect()
    assert not state.connected and not state.telephony
    desk, _, _, _ = make_desk(tmp_path, bt=FakeBluetooth(paired=False))
    with pytest.raises(PhoneError) as e:
        await desk.connect()
    assert e.value.status == 404


# ---- HTTP ---------------------------------------------------------------------------------------------------------
def client(tmp_path, token: str | None = TOKEN) -> TestClient:
    pe = PhoneEdgeSettings(data_dir=tmp_path, connect_wait_s=0.0, action_settle_s=0.0, kafka_bootstrap=None)
    cfg = Settings(phone_edge_token=token, phone_edge=pe)
    tel = FakeTelephony()

    def factory() -> PhoneApplication:
        return PhoneApplication(cfg, telephony=tel, bluetooth=FakeBluetooth(telephony=tel), phonebook=FakePhonebook(),
                                observability=False)  # fmt: skip

    return TestClient(create_app(factory))


def test_routes_need_the_token_and_speak_the_contracts(tmp_path):
    with client(tmp_path) as c:
        assert c.get("/healthz").json() == {"ok": True}
        assert c.get("/status").status_code == 401
        assert c.get("/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
        st = c.get("/status", headers=AUTH).json()
        assert st["bluetooth"]["connected"] and st["bluetooth"]["telephony"] and st["contacts_cached"] == 0
        assert c.post("/contacts/refresh", headers=AUTH).json()["contacts"] == 5
        assert c.get("/contacts/asha/number", headers=AUTH).json()["contacts"][0]["name"] == "Asha Rao"
        r = c.post("/calls/contact", headers=AUTH, json={"name": "ravi"})
        assert r.status_code == 409 and r.json()["candidates"] == ["Ravi Kumar", "Ravi Menon"]
        assert c.post("/calls", headers=AUTH, json={"number": "+15550100"}).status_code == 422
        r = c.post("/calls", headers=AUTH, json={"number": "1800 123 4567"})
        assert r.status_code == 200 and r.json()["number"] == "18001234567"
        assert [x["id"] for x in c.get("/calls", headers=AUTH).json()] == ["call1"]
        assert c.post("/calls/hangup", headers=AUTH).json()["calls"] == []
        full = c.get("/contacts", headers=AUTH).json()
        assert len(full["contacts"]) == 5 and full["refreshed_at"]
        assert c.get("/calls/missed?limit=5", headers=AUTH).json()[0]["kind"] == "missed"
        assert c.get("/calls/last", headers=AUTH).json()["name"] == "Bank Helpline"
        assert c.post("/bluetooth/disconnect", headers=AUTH).json()["connected"] is False
        assert c.post("/bluetooth/connect", headers=AUTH).json()["telephony"] is True
        ops = {op["operationId"] for p in c.get("/openapi.json").json()["paths"].values() for op in p.values()}
        assert {"dial_number", "dial_contact", "get_missedcalls", "get_number", "refresh_contacts", "last_called",
                "connect_bluetooth", "disconnect_bluetooth", "get_contacts", "answer_call", "hang_up", "hang_up_all",
                "put_on_hold", "release_on_hold", "send_tones"} <= ops  # fmt: skip


def test_refuses_to_start_without_a_token(tmp_path):
    with pytest.raises(RuntimeError, match="PHONE_EDGE_TOKEN"), client(tmp_path, token=None):
        pass


# ---- call control -------------------------------------------------------------------------------------------------
async def test_answer_a_ringing_call(tmp_path):
    desk, tel, _, _ = make_desk(tmp_path)
    with pytest.raises(PhoneError) as e:
        await desk.answer_call()
    assert e.value.status == 404, "nothing is ringing"
    call = tel.ring()
    out = await desk.answer_call()
    assert (out.action, out.call_id, out.calls[0].state) == ("answer_call", call.id, "active")
    assert tel.actions == [f"answer {call.id}"]


async def test_answering_a_waiting_call_holds_the_active_one(tmp_path):
    desk, tel, _, _ = make_desk(tmp_path)
    first = tel.ring()
    await desk.answer_call()
    second = tel.ring("+919845002345", state="waiting")
    out = await desk.answer_call(second.id)
    assert tel.actions[-1] == "hold_and_answer"
    assert {c.id: c.state for c in out.calls} == {first.id: "held", second.id: "active"}


async def test_hang_up_one_call_never_guesses(tmp_path):
    desk, tel, _, _ = make_desk(tmp_path)
    a = tel.ring()
    await desk.answer_call()
    out = await desk.hang_up()
    assert out.call_id == a.id and out.calls == []
    b, c = tel.ring(), tel.ring("+919845002345", state="waiting")
    with pytest.raises(PhoneError) as e:
        await desk.hang_up()
    assert e.value.status == 409 and {x["id"] for x in e.value.extra["candidates"]} == {b.id, c.id}
    out = await desk.hang_up(c.id)
    assert [x.id for x in out.calls] == [b.id]
    with pytest.raises(PhoneError) as e:
        await desk.hang_up("call99")
    assert e.value.status == 404


async def test_hang_up_all_ends_a_conference(tmp_path):
    desk, tel, _, _ = make_desk(tmp_path)
    with pytest.raises(PhoneError) as e:
        await desk.hang_up_all()
    assert e.value.status == 404
    tel.ring(state="active")
    tel.ring("+919845002345", state="active")
    out = await desk.hang_up_all()
    assert out.calls == [] and tel.actions == ["hangup_all"]


async def test_hang_up_all_still_ends_a_call_the_edge_cannot_see(tmp_path):
    """Call audio up but no call listed (what PipeWire 1.4.2 did before GetCalls): HangupAll must still go out."""
    desk, tel, _, _ = make_desk(tmp_path)
    tel.link = "active"
    await desk.hang_up_all()
    assert tel.actions == ["hangup_all"]


async def test_hold_and_release(tmp_path):
    desk, tel, _, _ = make_desk(tmp_path)
    with pytest.raises(PhoneError) as e:
        await desk.put_on_hold()
    assert e.value.status == 404, "no active call"
    call = tel.ring(state="active")
    out = await desk.put_on_hold()
    assert out.calls[0].state == "held" and out.call_id == call.id
    with pytest.raises(PhoneError) as e:
        await desk.put_on_hold()
    assert e.value.status == 409, "already on hold: holding again would swap, so it is refused"
    out = await desk.release_on_hold()
    assert out.calls[0].state == "active" and tel.actions == ["swap", "swap"]
    with pytest.raises(PhoneError) as e:
        await desk.release_on_hold()
    assert e.value.status == 404, "nothing on hold"


async def test_holding_the_only_call_is_reported_as_not_supported(tmp_path):
    """PipeWire 1.4.2 refuses SwapCalls / HoldAndAnswer with a single call (InvalidState): say so plainly."""
    tel = FakeTelephony(refuse=DbusError("org.pipewire.Telephony.Error.InvalidState", "wrong state"))
    tel.ring(state="active")
    desk, _, _, _ = make_desk(tmp_path, tel=tel)
    with pytest.raises(PhoneError) as e:
        await desk.put_on_hold()
    assert e.value.status == 501 and "only call" in e.value.detail


async def test_hold_refused_with_two_calls_is_reported_as_is(tmp_path):
    tel = FakeTelephony(refuse=DbusError("org.pipewire.Telephony.Error.InvalidState", "wrong state"))
    tel.ring(state="active")
    tel.ring("+919845002345", state="waiting")
    desk, _, _, _ = make_desk(tmp_path, tel=tel)
    with pytest.raises(PhoneError) as e:
        await desk.put_on_hold()
    assert e.value.status == 409 and "wrong state" in e.value.detail


class LingeringTelephony(FakeTelephony):
    """A hung-up call stays listed as active for a few reads, as the real phone does for a moment."""

    def __init__(self) -> None:
        super().__init__()
        self.ending: list = []
        self.reads_left = 0

    async def calls(self):
        if self.reads_left:
            self.reads_left -= 1
            return list(self.ending)
        return list(self.live)

    async def hangup_all(self) -> None:
        self.ending, self.reads_left = list(self.live), 3
        await super().hangup_all()


async def test_hang_up_reports_the_calls_once_the_phone_has_dropped_them(tmp_path):
    tel = LingeringTelephony()
    tel.ring(state="active")
    desk, _, _, _ = make_desk(tmp_path, tel=tel)
    out = await desk.hang_up_all()
    assert out.calls == [], "the result must not show the call that was just hung up"


async def test_call_control_needs_the_phone(tmp_path):
    desk, _, _, _ = make_desk(tmp_path, tel=FakeTelephony(connected=False))
    for action in (desk.answer_call, desk.hang_up, desk.hang_up_all, desk.put_on_hold, desk.release_on_hold):
        with pytest.raises(PhoneError) as e:
            await action()
        assert e.value.status == 503


async def test_get_contacts_returns_the_whole_cache(tmp_path):
    pb = FakePhonebook()
    desk, _, _, _ = make_desk(tmp_path, pb=pb)
    full = await desk.get_contacts()
    assert [c.name for c in full.contacts] == ["Asha Rao", "Bank Helpline", "Lena Fischer", "Ravi Kumar", "Ravi Menon"]
    await desk.get_contacts()
    assert len(pb.pulls) == 1, "served from the cache"
    await desk.get_contacts(refresh=True)
    assert len(pb.pulls) == 2


async def test_send_tones_on_the_active_call(tmp_path):
    desk, tel, _, _ = make_desk(tmp_path)
    with pytest.raises(PhoneError) as e:
        await desk.send_tones("1")
    assert e.value.status == 404, "no active call"
    tel.ring(state="incoming")
    with pytest.raises(PhoneError) as e:
        await desk.send_tones("1")
    assert e.value.status == 404, "a ringing call is not active yet"
    call = tel.live[0]
    await desk.answer_call()
    out = await desk.send_tones("12*#a")
    assert (out.action, out.call_id) == ("send_tones", call.id) and tel.actions[-1] == "tones 12*#A"
    with pytest.raises(PhoneError) as e:
        await desk.send_tones("1;reboot")
    assert e.value.status == 422


def test_send_tones_route_validates_the_keys(tmp_path):
    with client(tmp_path) as c:
        assert c.post("/calls/tones", headers=AUTH, json={"tones": "9; rm"}).status_code == 422
        assert c.post("/calls/tones", headers=AUTH, json={"tones": ""}).status_code == 422
        r = c.post("/calls/tones", headers=AUTH, json={"tones": "1"})
        assert r.status_code == 404 and r.json()["detail"] == "no active call to send tones to"


async def test_the_contacts_cache_is_refreshed_on_a_timer_but_never_during_a_call(tmp_path):
    from types import SimpleNamespace

    from miva_phone.application import PhoneApplication

    desk, tel, _, _ = make_desk(tmp_path)
    pulls = []
    real = desk.refresh_contacts

    async def counted():
        pulls.append(1)
        return await real()

    desk.refresh_contacts = counted  # type: ignore[method-assign]
    rounds = []

    async def sleep(_s):
        rounds.append(1)
        if len(rounds) == 2:
            tel.ring(state="active")  # round 2: a call is up -> skipped
        if len(rounds) == 3:
            tel.live = []
            desk.refresh_contacts = lambda: (_ for _ in ()).throw(RuntimeError("phone away"))  # round 3: fails
        if len(rounds) == 4:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await PhoneApplication._refresh_contacts(SimpleNamespace(desk=desk), 3600, sleep=sleep)  # type: ignore[arg-type]
    assert len(pulls) == 1, "refreshed once when idle; skipped during the call; a failure keeps the loop going"
