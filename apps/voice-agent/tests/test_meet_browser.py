"""Real headless Chrome against the local fake Meet page. Proves the in-page audio bridge, DOM watcher,
keyframe canvas capture, chat and the whole composed session work in a browser, on the Mac, offline."""

import asyncio

import pytest
from miva_config import Settings
from miva_config.config import ConversationSettings, KeyframeSettings, MeetSettings
from miva_contracts import JoinRequest, SpeakerTrust
from miva_voice.application import Ports, VoiceAgentApplication
from miva_voice.audio.pcm import tone
from miva_voice.core.clock import SystemClock
from miva_voice.core.topics import ACTIVE_SPEAKERS, AUDIO_MIX, AUDIO_TRACK, ROSTER, UTTERANCE
from miva_voice.keyframes.redactor import NoopRedactor
from miva_voice.keyframes.sources import PageCanvasSource
from miva_voice.meet.audio import PageAudioBridge
from miva_voice.meet.browser import BrowserSession
from miva_voice.meet.chat import MeetChat
from miva_voice.meet.dom_watcher import MeetDomWatcher
from miva_voice.meet.harness import HarnessServer
from miva_voice.meet.join import JoinFlow
from miva_voice.meet.selectors import FAKE
from miva_voice.testing.fakes import FakeResponder, FakeTranscriber

pytestmark = pytest.mark.browser


def _cfg(tmp_path, **kw) -> Settings:
    return Settings(
        _env_file=None,
        meet=MeetSettings(
            headless=True,
            selector_profile="fake",
            chrome_profile_dir=tmp_path / "profile",
            join_timeout_s=10,
            viewport_width=1280,
            viewport_height=800,
        ),
        keyframes=KeyframeSettings(store_dir=tmp_path / "kf", poll_interval_s=0.2, settle_frames=2, min_interval_s=0.5),
        conversation=ConversationSettings(transcript_dir=tmp_path / "tr"),
        **kw,
    )


@pytest.fixture
def harness():
    with HarnessServer() as h:
        yield h


@pytest.fixture
async def browser(tmp_path):
    try:
        async with BrowserSession(_cfg(tmp_path).meet) as b:
            yield b
    except Exception as e:  # no Chrome on this machine
        if "Executable doesn't exist" in str(e) or "chrome" in str(e).lower() and "not found" in str(e).lower():
            pytest.skip(f"Chrome not available: {e}")
        raise


async def _page_with_bridge(browser, bus):
    bridge = PageAudioBridge(bus)
    await bridge.install(browser.context)
    page = browser.context.pages[0] if browser.context.pages else await browser.context.new_page()
    await bridge.attach(page)
    return page, bridge


async def test_join_and_dom_watcher(browser, harness, bus):
    page, _ = await _page_with_bridge(browser, bus)
    await JoinFlow(page, FAKE, 10).join(harness.url)
    roster, speakers = bus.subscribe(ROSTER), bus.subscribe(ACTIVE_SPEAKERS)
    watcher = MeetDomWatcher(page, FAKE, bus, SystemClock())
    await page.evaluate("harness.setSpeaking(['p-asha', 'p-self'])")
    await watcher.step()
    snap = await roster.get(2)
    names = {p.name: p for p in snap.participants}
    assert set(names) == {"Asha Rao", "Tom Okafor", "Guest 4821", "MIVA"} and names["MIVA"].is_self
    assert (await speakers.get(2)).participant_ids == frozenset({"p-asha"}), "the bot's own tile is excluded"
    await JoinFlow(page, FAKE).leave()
    assert await page.evaluate("harness.left") is True


async def test_admit_watcher_admits_lobby_and_never_denies(browser, harness, bus):
    from miva_voice.meet.admit import AdmitWatcher

    page, _ = await _page_with_bridge(browser, bus)
    await JoinFlow(page, FAKE, 10).join(harness.url)
    admit = AdmitWatcher(page, FAKE)
    assert await page.evaluate("harness.access()") == "trusted"
    assert await admit.open_access() is True
    assert await page.evaluate("harness.access()") == "open"
    assert await admit.step() is False  # nobody waiting
    await page.evaluate("harness.knock('Jordan Lee')")
    await page.evaluate("harness.knock('Sam Patel')")
    assert await admit.step() and await admit.step()
    assert await admit.step() is False
    names = await page.evaluate("harness.names()")
    assert {"Jordan Lee", "Sam Patel"} <= set(names) and admit.admitted == 2


async def test_page_bridge_captures_remote_audio_and_injects_mic(browser, harness, bus):
    page, bridge = await _page_with_bridge(browser, bus)
    mix, tracks = bus.subscribe(AUDIO_MIX, 2048), bus.subscribe(AUDIO_TRACK, 2048)
    await JoinFlow(page, FAKE, 10).join(harness.url)
    # Like real Meet (seen 2026-11-28): the page never plays the remote track through an element of its own,
    # so Chrome would hand Web Audio pure zeros unless the bridge attaches its own sink.
    await page.evaluate("harness.attachRemote = false")
    await page.evaluate("harness.remoteVoice(220, 1.5, 0.5)")
    import numpy as np
    from miva_voice.audio.pcm import dbfs, to_float

    loud = False
    for _ in range(60):
        c = await mix.get(3)
        assert c.sample_rate == 16_000
        if dbfs(to_float(c.pcm)) > -30:
            loud = True
            break
    assert loud, "remote WebRTC audio reached Python through the page bridge"
    t = await tracks.get(3)
    assert t.source_id.startswith("track:")
    assert (await bridge.state())["tracks"] >= 1

    await bridge.play(tone(440, 1.0, rate=24_000, amp=0.5), 24_000)
    levels = []
    for _ in range(10):
        await asyncio.sleep(0.05)
        levels.append(await page.evaluate("harness.micLevel()"))
    assert max(levels) > 0.05, "MIVA's audio is what Meet hears as the microphone"
    await bridge.flush()
    assert (await bridge.state())["playing"] == 0
    assert np.isfinite(max(levels))


async def test_page_bridge_taps_audiocontext_playout_like_real_meet(browser, harness, bus):
    from miva_voice.audio.pcm import dbfs, to_float

    page, bridge = await _page_with_bridge(browser, bus)
    mix = bus.subscribe(AUDIO_MIX, 2048)
    await JoinFlow(page, FAKE, 10).join(harness.url)
    await page.evaluate("harness.playoutVoice(300, 1.5, 0.5)")
    loud = False
    for _ in range(60):
        c = await mix.get(3)
        if dbfs(to_float(c.pcm)) > -30:
            loud = True
            break
    assert loud, "audio the page plays through its own AudioContext reaches Python"
    assert (await bridge.state())["playoutTaps"] >= 1


async def test_canvas_keyframe_source_and_chat(browser, harness, bus):
    page, _ = await _page_with_bridge(browser, bus)
    await JoinFlow(page, FAKE, 10).join(harness.url)
    src = PageCanvasSource(page, FAKE, SystemClock())
    assert await src.grab() is None, "not sharing -> no frame"
    await page.evaluate("harness.startShare('Asha Rao')")
    await asyncio.sleep(0.5)
    f = await src.grab()
    assert f is not None and f.image.size == (1280, 720) and f.presenter == "Asha Rao"
    await page.evaluate("harness.stopShare()")
    await asyncio.sleep(0.2)
    assert await src.grab() is None
    await MeetChat(page, FAKE).send("CH07: copying side A to B")
    assert await page.evaluate("harness.chat") == ["CH07: copying side A to B"]


async def test_full_session_diarizes_and_answers_on_wake(tmp_path, harness):
    tr = FakeTranscriber(["the side B file looks short", "MIVA, what is on the screen?"])
    responder = FakeResponder([tone(330, 0.6, rate=24_000, amp=0.5)], said=[" Side B is", " short."])
    ports = Ports(tr, responder, NoopRedactor())
    try:
        app = VoiceAgentApplication(_cfg(tmp_path), ports=ports, observability=False)
        await app.__aenter__()
    except Exception as e:
        pytest.skip(f"Chrome not available: {e}")
    try:
        session = await app.join(JoinRequest(meet_url=harness.url, incident_id="INC-9", domain_restricted=True))
        page, utts = session.page, session.p.bus.subscribe(UTTERANCE)
        await page.evaluate("harness.startShare('Asha Rao')")
        await page.evaluate("harness.setSpeaking(['p-asha'])")
        await asyncio.sleep(0.5)
        await page.evaluate("harness.remoteVoice(200, 1.4, 0.5)")
        u1 = (await utts.get(10)).utterance
        assert u1.text == "the side B file looks short"
        assert u1.speaker.display_name == "Asha Rao" and u1.speaker.trust == SpeakerTrust.MEDIUM
        assert u1.speaker.role == "shift_lead" and u1.incident_id == "INC-9"
        assert responder.sessions == [], "no Live connection while nobody calls MIVA"

        await page.evaluate("harness.setSpeaking(['p-tom'])")
        await page.evaluate("harness.remoteVoice(250, 1.4, 0.5)")
        for _ in range(100):
            if responder.sessions and responder.sessions[0].contexts:
                break
            await asyncio.sleep(0.1)
        assert len(responder.sessions) == 1
        ctx = responder.sessions[0].contexts[0]
        assert ctx.keyframes, "latest screen keyframes go with the question"
        assert any("side B" in u.text for u in ctx.transcript)
        levels = []
        for _ in range(20):
            await asyncio.sleep(0.05)
            levels.append(await page.evaluate("harness.micLevel()"))
        assert max(levels) > 0.05, "MIVA's answer was spoken into the call"
        for _ in range(50):
            u = (await utts.get(5)).utterance
            if u.source == "miva":
                break
        assert u.text == "Side B is short." and u.speaker.display_name == "MIVA" and u.session_id == session.session_id
        assert u.incident_id == "INC-9"
        st = app.status()
        assert st.active and st.conversation_state == "engaged" and st.utterances >= 1 and st.keyframes >= 1
        assert "transcription" in st.workers and "keyframes.capture" in st.workers
    finally:
        await app.__aexit__(None, None, None)
    assert (tmp_path / "tr").glob("*.jsonl")


async def test_calibration_probe_reports_names_and_speaking_changes(browser, harness, bus):
    from miva_voice.meet.calibrate import TileProbe, format_sample

    page, _ = await _page_with_bridge(browser, bus)
    await JoinFlow(page, FAKE, 10).join(harness.url)
    probe = TileProbe(page)
    await probe.install()
    await probe.install()  # idempotent: one observer, not two
    quiet = {t["id"]: t for t in await probe.sample()}
    assert {x["text"] for x in quiet["p-asha"]["texts"]} == {"Asha Rao"}
    await page.evaluate("harness.setSpeaking(['p-asha'])")
    await asyncio.sleep(0.05)  # MutationObserver callbacks are async
    talking = {t["id"]: t for t in await probe.sample()}
    assert [c["change"] for c in talking["p-asha"]["changed"]] == ["TILE @data-speaking: ∅ -> true"]
    assert talking["p-asha"]["changed"][0]["count"] == 1
    assert "data-speaking" in format_sample(list(talking.values()))
    assert all(not t["changed"] for t in await probe.sample()), "counts reset after each sample"


async def test_dom_watcher_detects_speaking_from_level_indicator_activity(browser, harness, bus):
    """Real Meet (calibrated 2026-11-29) has no static speaking marker; the level indicator churns instead."""
    page, _ = await _page_with_bridge(browser, bus)
    await JoinFlow(page, FAKE, 10).join(harness.url)
    speakers = bus.subscribe(ACTIVE_SPEAKERS, 16)
    watcher = MeetDomWatcher(page, FAKE, bus, SystemClock())

    async def active() -> frozenset[str]:
        await watcher.step()
        return (await speakers.get(2)).participant_ids

    assert await active() == frozenset()  # first step installs the observer
    await page.evaluate("harness.pulse('p-tom'); harness.pulse('p-self')")
    await asyncio.sleep(0.05)
    assert await active() == frozenset({"p-tom"}), "activity marks a speaker; the bot's own tile is excluded"
    await asyncio.sleep(FAKE.speaking_hold_ms / 1000 + 0.1)
    assert await active() == frozenset(), "speaking ends once the indicator goes still"

    await page.evaluate("harness.nestSelf('p-tom')")  # self view floating inside Tom's tile
    roster = bus.subscribe(ROSTER, 16)
    await page.evaluate("harness.pulse('p-self')")
    await asyncio.sleep(0.05)
    assert await active() == frozenset(), "the nested self tile's activity is not Tom's"
    tom = next(p for p in (await roster.get(2)).participants if p.participant_id == "p-tom")
    assert tom.name == "Tom Okafor" and not tom.is_self, "Tom's tile does not inherit the nested self marker"
