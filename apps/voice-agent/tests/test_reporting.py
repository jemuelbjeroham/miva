"""Leaving a bridge hands the transcript to the backend (learning loop), and never fails the leave."""

import json
from datetime import UTC, datetime, timedelta

import httpx
from miva_config import Settings
from miva_contracts import Speaker, SpeakerTrust, Utterance
from miva_voice.application import Ports, VoiceAgentApplication
from miva_voice.keyframes.redactor import NoopRedactor
from miva_voice.reporting import HttpMeetingReporter, build_transcript
from miva_voice.testing.fakes import FakeReporter, FakeResponder, FakeTranscriber
from pydantic import SecretStr

T0 = datetime(2026, 11, 29, 22, 5, tzinfo=UTC)


def utts() -> list[Utterance]:
    asha = Speaker(speaker_id="p-asha", display_name="Asha Rao", email="asha@example.com", trust=SpeakerTrust.MEDIUM)
    return [
        Utterance(ts=T0, speaker=asha, text="CH-04 A is black", source="meet"),
        Utterance(ts=T0 + timedelta(seconds=2), speaker=asha, text="CH-04 A is bl", is_final=False),
        Utterance(ts=T0 + timedelta(seconds=9), speaker=Speaker.miva(), text="Side B is clean.", source="miva"),
    ]


def test_transcript_keeps_final_lines_and_drops_addresses():
    t = build_transcript(utts(), incident_id="INC-1", session_id="S-1", meet_url="https://meet.google.com/a")
    assert [u.text for u in t.utterances] == ["CH-04 A is black", "Side B is clean."]
    assert all(u.speaker.email is None for u in t.utterances) and t.started_at == T0


async def test_http_reporter_posts_with_the_service_token():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(202, json={"summarizing": True})

    cfg = Settings(_env_file=None, backend_url="http://backend:8000/", meet_bot_token=SecretStr("tok"))
    rep = HttpMeetingReporter(cfg, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    t = build_transcript(utts(), incident_id="INC-1", session_id="S-1", meet_url=None)
    assert await rep.meeting_ended(t) is True
    assert str(seen[0].url) == "http://backend:8000/meetings/transcript"
    assert seen[0].headers["authorization"] == "Bearer tok" and json.loads(seen[0].content)["incident_id"] == "INC-1"


async def test_http_reporter_failure_is_a_logged_false_not_an_error():
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    rep = HttpMeetingReporter(Settings(_env_file=None), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await rep.meeting_ended(build_transcript(utts(), incident_id="I", session_id="S", meet_url=None)) is False


class _Ledger:
    def all(self):
        return utts()


class _Parts:
    ledger = _Ledger()


class _Session:
    def __init__(self, incident_id):
        self.incident_id, self.session_id, self.meet_url, self.p = incident_id, "S-9", None, _Parts()
        self.stopped = False

    async def stop(self):
        self.stopped = True


async def _app(reporter) -> VoiceAgentApplication:
    ports = Ports(FakeTranscriber(), FakeResponder([]), NoopRedactor(), reporter=reporter)
    return await VoiceAgentApplication(Settings(_env_file=None), ports=ports, observability=False).__aenter__()


async def test_leave_reports_the_call_only_for_an_incident():
    rep = FakeReporter()
    app = await _app(rep)
    app.session = _Session("INC-9")
    await app.leave()
    app.session = _Session(None)  # an ad-hoc call: nothing to summarize
    await app.leave()
    assert [t.incident_id for t in rep.sent] == ["INC-9"] and len(rep.sent[0].utterances) == 2
    await app.__aexit__(None, None, None)


async def test_leave_succeeds_when_the_backend_is_down():
    app = await _app(FakeReporter(fail=True))
    s = app.session = _Session("INC-9")
    await app.leave()
    assert s.stopped and app.session is None
    await app.__aexit__(None, None, None)


async def test_reporting_logs_counts_never_transcript_text(caplog):
    import logging

    caplog.set_level(logging.DEBUG, logger="miva_voice")

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(202, json={"summarizing": True})

    rep = HttpMeetingReporter(Settings(_env_file=None), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await rep.meeting_ended(build_transcript(utts(), incident_id="INC-1", session_id="S-1", meet_url=None))
    app = await _app(FakeReporter())
    app.session = _Session(None)
    await app.leave()
    await app.__aexit__(None, None, None)
    msgs = [r.getMessage() for r in caplog.records]
    assert "transcript handed to the backend" in msgs and "call had no incident: transcript not reported" in msgs
    assert not [r for r in caplog.records if "is black" in str(r.__dict__) or "asha@example.com" in str(r.__dict__)]
