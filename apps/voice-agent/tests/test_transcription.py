import asyncio
from datetime import timedelta

from miva_contracts import SpeakerTrust
from miva_voice.audio.pcm import silence, tone
from miva_voice.audio.vad import EnergyVad, VadSegmenter
from miva_voice.core.events import AudioChunk, Participant, RosterSnapshot
from miva_voice.core.topics import AUDIO_MIX, PARTIAL, UTTERANCE
from miva_voice.diarization.attributor import SpeakerAttributor
from miva_voice.diarization.identity import IdentityResolver
from miva_voice.diarization.roster import RosterState
from miva_voice.diarization.timeline import IntervalTimeline
from miva_voice.testing.fakes import FakeTranscriber
from miva_voice.transcript.ledger import JsonlSink, TranscriptLedger
from miva_voice.transcript.pipeline import TranscriptionPipeline


def _pipeline(bus, clock, directory, transcriber, tmp_path, idle_close_s=20.0):
    tl, roster = IntervalTimeline(), RosterState()
    roster.update(RosterSnapshot(clock.now(), (Participant("p-asha", "Asha Rao"),)))
    tl.observe(clock.now(), frozenset({"p-asha"}))
    attr = SpeakerAttributor(tl, roster, IdentityResolver(directory, meeting_domain_restricted=True))
    ledger = TranscriptLedger(bus, sinks=[JsonlSink(tmp_path / "t.jsonl")])
    p = TranscriptionPipeline(
        audio=bus.subscribe(AUDIO_MIX),
        segmenter=VadSegmenter(EnergyVad()),
        transcriber=transcriber,
        attributor=attr,
        ledger=ledger,
        bus=bus,
        clock=clock,
        session_id="MEET-1",
        incident_id="INC-7",
        idle_close_s=idle_close_s,
    )
    return p, ledger


def _feed(bus, pcm, t0, ms=100):
    step = 2 * 16_000 * ms // 1000
    for i in range(0, len(pcm), step):
        bus.publish(AUDIO_MIX, AudioChunk("mix", pcm[i : i + step], 16_000, t0 + timedelta(seconds=i / 32_000)))


async def test_speech_becomes_attributed_utterance(bus, clock, directory, tmp_path):
    tr = FakeTranscriber(["CH07 side B looks short"])
    p, ledger = _pipeline(bus, clock, directory, tr, tmp_path)
    utts, partials = bus.subscribe(UTTERANCE), bus.subscribe(PARTIAL)
    task = asyncio.create_task(p.run())
    _feed(bus, silence(0.5) + tone(200, 1.2) + silence(1.0), clock.now())
    u = (await utts.get(2)).utterance
    assert u.text == "CH07 side B looks short"
    assert u.speaker.display_name == "Asha Rao" and u.speaker.trust == SpeakerTrust.MEDIUM
    assert u.incident_id == "INC-7" and u.session_id == "MEET-1" and u.end_ts > u.ts
    assert (await partials.get(1)).text.startswith("CH07")
    assert (tmp_path / "t.jsonl").read_text().count("CH07") == 1
    assert len(ledger) == 1
    task.cancel()


async def test_silence_never_opens_the_transcriber(bus, clock, directory, tmp_path):
    tr = FakeTranscriber()
    p, _ = _pipeline(bus, clock, directory, tr, tmp_path)
    task = asyncio.create_task(p.run())
    _feed(bus, silence(3.0), clock.now())
    await asyncio.sleep(0.05)
    assert tr.opens == 0, "idle meeting must cost nothing"
    task.cancel()


async def test_transcriber_closes_after_idle(bus, clock, directory, tmp_path):
    tr = FakeTranscriber(["hello"])
    p, _ = _pipeline(bus, clock, directory, tr, tmp_path, idle_close_s=5)
    utts = bus.subscribe(UTTERANCE)
    task = asyncio.create_task(p.run())
    _feed(bus, tone(200, 1.0) + silence(1.0), clock.now())
    await utts.get(2)
    clock.advance(6)
    await p._maybe_close_idle()
    assert tr.streams[0].closed
    task.cancel()


async def test_dropped_transcriber_stream_reopens_on_next_speech(bus, clock, directory, tmp_path):
    tr = FakeTranscriber(["first line", "second line"])
    p, _ = _pipeline(bus, clock, directory, tr, tmp_path)
    utts = bus.subscribe(UTTERANCE)
    task = asyncio.create_task(p.run())
    _feed(bus, tone(200, 1.0) + silence(1.0), clock.now())
    assert (await utts.get(2)).utterance.text == "first line"
    await tr.streams[0].drop()
    await asyncio.sleep(0.05)
    _feed(bus, tone(200, 1.0) + silence(1.0), clock.now() + timedelta(seconds=3))
    assert (await utts.get(2)).utterance.text == "second line", "MIVA keeps transcribing after a drop"
    assert tr.opens == 2
    task.cancel()


async def test_a_stream_dropped_mid_speech_reopens_at_once_not_at_the_next_pause(bus, clock, directory, tmp_path):
    """Gemini closed the stream (1008) while someone was still talking: the rest of that speech goes to a fresh
    stream straight away (before, MIVA was deaf until the speaker paused)."""
    tr = FakeTranscriber(["the restart is", "MIVA what is next"])
    p, _ = _pipeline(bus, clock, directory, tr, tmp_path)
    utts = bus.subscribe(UTTERANCE)
    task = asyncio.create_task(p.run())
    t0 = clock.now()
    _feed(bus, tone(200, 1.0), t0)
    await asyncio.sleep(0.05)
    await tr.streams[0].drop()
    await asyncio.sleep(0.05)
    _feed(bus, tone(200, 1.0) + silence(1.0), t0 + timedelta(seconds=1))
    first, second = (await utts.get(2)).utterance, (await utts.get(2)).utterance
    assert first.text == "the" and second.text == "MIVA what is next", "the rest was heard on a new stream"
    assert tr.opens == 2
    task.cancel()


async def test_gemini_stream_emits_one_final_with_full_text():
    """Replays the server messages observed from gemini-3.5-transcribe-live (2026-11-28)."""
    from google.genai import types
    from miva_voice.transcription.gemini_live import _GeminiStream

    def sc(**kw):
        return types.LiveServerMessage(server_content=types.LiveServerContent(**kw))

    msgs = [
        sc(interim_input_transcription=types.Transcription(text="MIVA")),
        sc(interim_input_transcription=types.Transcription(text="Miva, what is the")),
        sc(input_transcription=types.Transcription(text="MIVA, what is the status of channel two?")),
        sc(generation_complete=True),
        sc(turn_complete=True),
    ]

    class Session:
        async def send_realtime_input(self, **kw):
            pass

        async def receive(self):
            for m in msgs:
                yield m
            await asyncio.sleep(3600)

    class CM:
        async def __aexit__(self, *a):
            pass

    stream = _GeminiStream(CM(), Session(), 16_000)
    await stream.begin_segment()
    got = []
    async for r in stream.results():
        got.append(r)
        if r.is_final:
            break
    await stream.close()
    assert [r.is_final for r in got] == [False, False, True]
    assert got[-1].text == "MIVA, what is the status of channel two?"


async def test_gemini_stream_keeps_each_final_when_the_next_segment_starts_before_it_arrives():
    """Bridge 2026-12-29: "MIVA, you're there?" then "MIVA" 3 s later. The second segment began before the first's
    final came back; the second's final was then sent as an interim, so every final after it arrived one segment late
    and MIVA woke only when someone spoke again."""
    from google.genai import types
    from miva_voice.transcription.gemini_live import _GeminiStream

    def sc(**kw):
        return types.LiveServerMessage(server_content=types.LiveServerContent(**kw))

    started = asyncio.Event()

    class Session:
        async def send_realtime_input(self, **kw):
            pass

        async def receive(self):
            await started.wait()  # both segments are open before any result comes back
            for m in (
                sc(input_transcription=types.Transcription(text="MIVA, you're there?")),
                sc(generation_complete=True),
                sc(turn_complete=True),
                sc(generation_complete=True),  # a segment with nothing recognised
                sc(turn_complete=True),
                sc(interim_input_transcription=types.Transcription(text="MIVA")),
                sc(input_transcription=types.Transcription(text="MIVA.")),
                sc(generation_complete=True),
                sc(turn_complete=True),
            ):
                yield m
            await asyncio.sleep(3600)

    class CM:
        async def __aexit__(self, *a):
            pass

    stream = _GeminiStream(CM(), Session(), 16_000)
    for _ in range(3):
        await stream.begin_segment()
    started.set()
    got = []
    async for r in stream.results():
        got.append((r.text, r.is_final))
        if sum(f for _, f in got) == 3:
            break
    await stream.close()
    assert got == [("MIVA, you're there?", True), ("", True), ("MIVA", False), ("MIVA.", True)]


def test_join_handles_case_changes_between_cumulative_interims():
    from miva_voice.transcript.pipeline import _join

    t = ""
    for part in ["MIVA", "Miva, what", "Miva, what is the"]:
        t = _join(t, part)
    assert t == "Miva, what is the"
    assert _join("hello", "there") == "hello there"
