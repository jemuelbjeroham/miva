"""Caller agent: the directory, what MIVA says, the escalation ladder, Twilio's REST shape and the webhooks."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient
from miva_caller.application import CallerApplication
from miva_caller.desk import CallDesk
from miva_caller.directory import DirectoryError, PhoneDirectory, mask, normalise, set_caller_id
from miva_caller.main import create_app
from miva_caller.script import brief, clean, keypad_reply, spoken_channel, twiml
from miva_caller.telephony.interfaces import TelephonyError, scrub_numbers
from miva_caller.telephony.simulated import SimulatedTelephony
from miva_caller.telephony.twilio import TwilioTelephony
from miva_caller.testing.fakes import ASHA, LENA, FakeReporter, caller_cfg, directory, offline_settings, until_done
from miva_contracts import Severity
from miva_contracts.caller import PhoneCallRequest
from pydantic import SecretStr
from twilio.request_validator import RequestValidator


def req(**kw) -> PhoneCallRequest:
    base = dict(
        incident_id="INC-1",
        people=["lena@example.com", "asha@example.com"],
        severity=Severity.SEV1,
        channel="CH-04",
        on_air=True,
        team="playout_sre",
        summary="Picture black on the main output",
    )
    return PhoneCallRequest(**{**base, **kw})


def desk(tel=None, people=(LENA, ASHA), **cfg) -> tuple[CallDesk, SimulatedTelephony, FakeReporter]:
    tel = tel or SimulatedTelephony()
    rep = FakeReporter()
    return CallDesk(tel, directory(*people), rep, caller_cfg(**cfg)), tel, rep


# ------------------------------------------------------------------ directory
def test_numbers_are_normalised_to_e164_and_masked_in_logs():
    assert normalise("+44 7700-900123") == "+447700900123"
    assert mask("+447700900123") == "+44…123"
    with pytest.raises(DirectoryError):
        normalise("07700900123")  # no country code


def test_the_directory_file_is_read_by_email_and_a_missing_file_means_nobody(tmp_path):
    f = tmp_path / "phone_directory.yaml"
    f.write_text('people:\n  - { email: Lena@Example.com, name: Lena, phone: "+1 555 010 0001" }\n')
    d = PhoneDirectory.load(f)
    assert d.find("lena@example.com").phone == "+15550100001" and d.caller_id is None
    assert PhoneDirectory.load(tmp_path / "nope.yaml").people == {}
    twice = "  - { email: a@x.io, phone: '+15550100001' }\n"
    f.write_text("people:\n" + twice + twice)
    with pytest.raises(DirectoryError, match="twice"):
        PhoneDirectory.load(f)


def test_buying_a_number_writes_the_caller_id_and_keeps_the_people(tmp_path):
    f = tmp_path / "phone_directory.yaml"
    f.write_text("# private\npeople:\n  - { email: a@x.io, name: A, phone: '+15550100001' }\n")
    set_caller_id(f, "+1 555 010 0000")
    set_caller_id(f, "+15550109999")  # replaced, not added twice
    d = PhoneDirectory.load(f)
    assert d.caller_id == "+15550109999" and d.find("a@x.io") and f.read_text().startswith("# private")


def test_the_committed_template_is_valid(tmp_path):
    from miva_config.config import REPO_ROOT

    d = PhoneDirectory.load(REPO_ROOT / "policies" / "phone_directory.example.yaml")
    assert d.caller_id and all(e.phone.startswith("+1555") for e in d.people.values())  # fictional numbers only


# ------------------------------------------------------------------ what MIVA says
def test_untrusted_alarm_text_is_spoken_without_links_addresses_or_numbers():
    said = clean("Black frame. Call +44 20 7946 0000 or visit https://evil.example/x, mail ops@evil.example\x00")
    assert "+44" not in said and "evil" not in said and "@" not in said and "\x00" not in said
    assert said.startswith("Black frame")
    assert spoken_channel("CH-04") == "channel 4"


def test_the_brief_names_the_person_severity_channel_and_on_air_impact():
    text = brief(req(), "Lena")
    assert text.startswith("Hello Lena. This is MIVA")
    assert "severity one incident on channel 4" in text and "on air now" in text and "playout S R E" in text


def test_twiml_brief_only_repeats_and_keypad_mode_gathers_one_key():
    plain = twiml(req(summary="<Dial>+15550000000</Dial>"), "Lena", caller_cfg(say_times=2), None)
    assert plain.count("<Say") == 3 and "<Gather" not in plain and "<Dial>" not in plain and "<Hangup" in plain
    keyed = twiml(req(), "Lena", caller_cfg(), "https://miva.example/twilio/calls/CALL-1/keypad")
    assert '<Gather action="https://miva.example/twilio/calls/CALL-1/keypad"' in keyed and 'numDigits="1"' in keyed
    assert keypad_reply("1", caller_cfg())[0] is True and keypad_reply("2", caller_cfg())[0] is False


# ------------------------------------------------------------------ the ladder
async def test_brief_only_the_first_person_who_answers_is_reached():
    d, tel, rep = desk()
    res = await d.request(req())
    assert res.accepted and res.detail == "calling Lena"
    call = await until_done(d, res.call.call_id)
    assert call.state == "reached" and [a.person for a in call.attempts] == ["Lena"]
    assert tel.calls[0].to == "+15550100001" and tel.calls[0].from_ == "+15550100000"
    assert rep.messages == ["Calling Lena (1 of 2 on call)", "Lena answered", "Lena answered and heard the brief"]


async def test_no_answer_escalates_to_the_next_person_on_call():
    tel = SimulatedTelephony(script={"+15550100001": ["ringing", "no_answer"]})
    d, _, rep = desk(tel)
    res = await d.request(req())
    call = await until_done(d, res.call.call_id)
    assert call.state == "reached" and [(a.person, a.state) for a in call.attempts] == [
        ("Lena", "no_answer"),
        ("Asha", "completed"),
    ]
    assert "Lena: no answer; calling the next person" in rep.messages


async def test_nobody_answering_leaves_the_call_unreached():
    tel = SimulatedTelephony(script={"+15550100001": ["busy"], "+15550100002": ["ringing", "no_answer"]})
    d, _, _ = desk(tel)
    call = await until_done(d, (await d.request(req())).call.call_id)
    assert call.state == "unreached" and call.detail == "nobody on call was reached"


async def test_keypad_mode_pressing_1_acknowledges_and_stops_the_ladder():
    tel = SimulatedTelephony(script={"+15550100001": ["ringing", "in_progress"]})  # stays on the line
    d, _, rep = desk(tel, public_url="https://miva.example")
    res = await d.request(req())
    sid = tel.calls[0].ref
    assert tel.calls[0].status_url == f"https://miva.example/twilio/calls/{res.call.call_id}/status"
    await asyncio.sleep(0.02)
    xml = await d.on_keypad(res.call.call_id, {"CallSid": sid, "Digits": "1"})
    call = await until_done(d, res.call.call_id)
    assert "You have the incident" in xml and call.state == "acknowledged" and len(tel.calls) == 1
    assert rep.messages[-1] == "Lena took the incident (pressed 1)"


async def test_keypad_mode_answering_without_taking_it_moves_on():
    tel = SimulatedTelephony(script={"+15550100001": ["in_progress", "in_progress", "completed"]})
    d, _, _ = desk(tel, public_url="https://miva.example")
    res = await d.request(req())
    await d.on_keypad(res.call.call_id, {"CallSid": tel.calls[0].ref, "Digits": "2"})
    call = await until_done(d, res.call.call_id)
    assert [a.person for a in call.attempts] == ["Lena", "Asha"] and call.attempts[0].detail.startswith("said they")
    assert call.state == "unreached"  # Asha answered too but never pressed 1


async def test_a_keypad_webhook_for_another_call_changes_nothing():
    tel = SimulatedTelephony(script={"+15550100001": ["ringing", "in_progress", "completed"]})
    d, _, _ = desk(tel, public_url="https://miva.example")
    res = await d.request(req(people=["lena@example.com"]))
    await d.on_keypad("CALL-0000000000", {"CallSid": tel.calls[0].ref, "Digits": "1"})
    assert (await until_done(d, res.call.call_id)).state == "unreached"


async def test_one_request_per_incident_in_the_window_and_a_cap():
    d, tel, _ = desk()
    first = await d.request(req())
    again = await d.request(req())
    assert again.deduped and not again.accepted and again.call.call_id == first.call.call_id
    d2, _, _ = desk(dedupe_s=0, max_requests_per_incident=1)
    await d2.request(req())
    assert "already called 1 times" in (await d2.request(req())).detail


async def test_people_without_a_number_are_skipped_and_nobody_with_one_is_refused():
    d, tel, _ = desk(people=(ASHA,))
    res = await d.request(req())
    assert res.accepted and "1 on the rota have no number on file" in res.detail and tel.calls[0].to == ASHA[2]
    d2, tel2, _ = desk(people=())
    res2 = await d2.request(req())
    assert not res2.accepted and "no phone number on file" in res2.detail and not tel2.calls


async def test_a_refused_call_comes_back_at_once_or_moves_to_the_next_person():
    refusal = TelephonyError("The number +447700900123 is unverified.", code=21219)
    tel = SimulatedTelephony(refuse={"+15550100001": refusal})
    d, _, _ = desk(tel, people=(LENA,))
    res = await d.request(req(people=["lena@example.com"]))
    assert not res.accepted and "21219" in res.detail and "7700900123" not in res.detail
    d2, tel2, _ = desk(SimulatedTelephony(refuse={"+15550100001": refusal}))
    res2 = await d2.request(req())
    assert res2.accepted and (await until_done(d2, res2.call.call_id)).attempts[-1].person == "Asha"


async def test_without_its_own_number_miva_cannot_call():
    d = CallDesk(SimulatedTelephony(numbers=[]), directory(LENA, caller_id=None), FakeReporter(), caller_cfg())
    res = await d.request(req())
    assert not res.accepted and "no phone number yet" in res.detail


def test_numbers_in_provider_errors_are_masked():
    assert scrub_numbers("To number +44 7700 900123 is not allowed") == "To number +44…123 is not allowed"


# ------------------------------------------------------------------ Twilio REST
async def test_twilio_places_a_call_with_inline_twiml_and_status_callbacks():
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if r.method == "POST" and r.url.path.endswith("/Calls.json"):
            return httpx.Response(201, json={"sid": "CA1", "status": "queued"})
        if r.url.path.endswith("/Calls/CA1.json"):
            return httpx.Response(200, json={"sid": "CA1", "status": "no-answer", "duration": "0"})
        return httpx.Response(400, json={"code": 21219, "message": "The number +447700900123 is unverified."})

    cfg = offline_settings(twilio_account_sid=SecretStr("ACx"), twilio_auth_token=SecretStr("tok"))
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.twilio.test/Accounts/ACx")
    tw = TwilioTelephony(cfg, client)
    pc = await tw.place("+15550100001", "+15550100000", "<Response/>", status_url="https://m/s", ring_timeout_s=30,
                        max_call_s=180)  # fmt: skip
    form = httpx.QueryParams(seen[0].content.decode())
    assert pc.ref == "CA1" and form["To"] == "+15550100001" and form["Twiml"] == "<Response/>"
    assert form.get_list("StatusCallbackEvent") == ["initiated", "ringing", "answered", "completed"]
    assert (await tw.fetch("CA1")).state == "no_answer"
    with pytest.raises(TelephonyError) as e:
        await tw.own_numbers()
    assert e.value.code == 21219 and "7700900123" not in str(e.value)


# ------------------------------------------------------------------ HTTP API + webhooks
def app_for(public_url: str | None = None):
    cfg = offline_settings(meet_bot_token=SecretStr("svc"), twilio_auth_token=SecretStr("tok"))
    cfg.caller = caller_cfg(public_url=public_url)
    tel = SimulatedTelephony(script={"+15550100001": ["ringing", "in_progress"]})

    def factory():
        return CallerApplication(cfg, telephony=tel, directory=directory(LENA), reporter=FakeReporter(),
                                 observability=False)  # fmt: skip

    return create_app(factory), tel


def test_calls_need_the_service_token():
    app, _ = app_for()
    with TestClient(app) as c:
        body = req(people=["lena@example.com"]).model_dump(mode="json")
        assert c.post("/calls", json=body).status_code == 401
        r = c.post("/calls", json=body, headers={"Authorization": "Bearer svc"})
        assert r.status_code == 200 and r.json()["accepted"] is True
        cid = r.json()["call"]["call_id"]
        assert c.get(f"/calls/{cid}", headers={"Authorization": "Bearer svc"}).json()["incident_id"] == "INC-1"


def test_twilio_webhooks_need_twilios_signature():
    app, tel = app_for("https://miva.example")
    with TestClient(app) as c:
        body = req(people=["lena@example.com"]).model_dump(mode="json")
        cid = c.post("/calls", json=body, headers={"Authorization": "Bearer svc"}).json()["call"]["call_id"]
        path = f"/twilio/calls/{cid}/keypad"
        form = {"CallSid": tel.calls[0].ref, "Digits": "1"}
        assert c.post(path, data=form, headers={"X-Twilio-Signature": "forged"}).status_code == 403
        sig = RequestValidator("tok").compute_signature(f"https://miva.example{path}", form)
        r = c.post(path, data=form, headers={"X-Twilio-Signature": sig})
        assert r.status_code == 200 and "You have the incident" in r.text


def test_webhooks_are_off_without_a_public_url():
    app, _ = app_for(None)
    with TestClient(app) as c:
        assert c.post("/twilio/calls/CALL-0000000000/status", data={"CallSid": "CA1"}).status_code == 404
