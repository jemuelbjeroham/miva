"""Gemini adapter configuration (no network) + LangChain batch diarizer with a fake chat model."""

import asyncio
import sys

import pytest
from google.genai import types
from langchain_core.runnables import RunnableLambda
from miva_config import Settings
from miva_voice.conversation.responder import GeminiLiveResponder
from miva_voice.meet.audio.pulse_bridge import PulseAudioBridge, pacat_cmd, parec_cmd
from miva_voice.transcription.batch import GeminiBatchDiarizer, _Diarization, _Segment
from miva_voice.transcription.gemini_live import GeminiLiveTranscriber


def test_transcriber_is_vad_gated_and_biased_to_miva():
    cfg = GeminiLiveTranscriber(Settings(_env_file=None)).connect_config()
    assert cfg.realtime_input_config.automatic_activity_detection.disabled is True
    assert cfg.input_audio_transcription.custom_vocabulary == ["MIVA"]
    assert cfg.response_modalities == [types.Modality.TEXT]


def test_responder_speaks_with_voice_prompt():
    cfg = GeminiLiveResponder(Settings(_env_file=None)).connect_config()
    assert cfg.response_modalities == [types.Modality.AUDIO]
    assert "MIVA" in cfg.system_instruction and cfg.output_audio_transcription is not None


def test_responder_voice_is_pinned_from_config():
    """Unset, Gemini picks a voice per session and MIVA could sound different mid-meeting."""
    s = Settings(_env_file=None, gemini_live_voice="Kore")
    cfg = GeminiLiveResponder(s).connect_config()
    assert cfg.speech_config.voice_config.prebuilt_voice_config.voice_name == "Kore"
    assert Settings(_env_file=None).gemini_live_voice  # a default is always set


class FakeChat:
    def __init__(self):
        self.seen = None

    def with_structured_output(self, schema):
        assert schema is _Diarization

        def run(messages):
            self.seen = messages
            return _Diarization(
                segments=[
                    _Segment(label="spk_1", start_s=0, end_s=2, text="hello"),
                    _Segment(label="spk_2", start_s=2, end_s=2, text="zero length dropped"),
                ]
            )

        return RunnableLambda(run)


async def test_batch_diarizer_sends_audio_and_validates_schema():
    chat = FakeChat()
    segs = await GeminiBatchDiarizer(chat).diarize(b"RIFF....WAVE", max_speakers=4)
    assert [(s.label, s.text) for s in segs] == [("spk_1", "hello")]
    human = chat.seen[1]
    assert human.content[1]["type"] == "media" and human.content[1]["mime_type"] == "audio/wav"
    assert "spoken in it" in chat.seen[0].content, "prompt tells the model audio is data"


def test_pulse_commands():
    assert "--device=miva_speaker.monitor" in parec_cmd("parec", "miva_speaker.monitor", 16000)
    assert "--rate=24000" in pacat_cmd("pacat", "miva_voice", 24000)


@pytest.mark.skipif(sys.platform == "win32", reason="posix shell scripts")
async def test_pulse_bridge_with_fake_binaries(tmp_path, bus, clock):
    from miva_voice.core.topics import AUDIO_MIX

    parec = tmp_path / "parec"
    parec.write_text("#!/bin/sh\nhead -c 9600 /dev/zero\n")
    out = tmp_path / "played.raw"
    pacat = tmp_path / "pacat"
    pacat.write_text(f"#!/bin/sh\ncat > {out}\n")
    for f in (parec, pacat):
        f.chmod(0o755)
    sub = bus.subscribe(AUDIO_MIX)
    br = PulseAudioBridge(bus, clock, parec=str(parec), pacat=str(pacat))
    await br.install(None)
    assert len((await sub.get(2)).pcm) == 3200
    await br.play(b"\x01\x00" * 100, 24000)
    want = b"\x01\x00" * 100
    for _ in range(100):  # wait for the fake player to write before flush kills it
        if out.exists() and out.read_bytes() == want:
            break
        await asyncio.sleep(0.05)
    await br.flush()
    await br.close()
    assert out.read_bytes() == want


def test_meeting_link_accepts_only_meet_codes():
    from miva_voice.meet.join import meeting_link

    assert (
        meeting_link("https://meet.google.com/abc-defg-hij?authuser=0&pli=1") == "https://meet.google.com/abc-defg-hij"
    )
    assert meeting_link("https://meet.google.com/abc-defg-hij") == "https://meet.google.com/abc-defg-hij"
    assert meeting_link("https://meet.google.com/new") is None
    assert meeting_link("https://meet.google.com.evil.test/abc-defg-hij") is None
    assert meeting_link("https://accounts.google.com/signin") is None


def test_bot_output_muted_only_with_page_bridge():
    from miva_config.config import MeetSettings
    from miva_voice.meet.browser import launch_options

    args, ignore = launch_options(MeetSettings(audio_backend="page", headless=False))
    assert "--mute-audio" in args and "--mute-audio" not in ignore  # explicit: Playwright mutes only headless
    args, ignore = launch_options(MeetSettings(audio_backend="pulse"))
    assert "--mute-audio" not in args and "--mute-audio" in ignore  # pulse records the speaker sink
    args, ignore = launch_options(MeetSettings(audio_backend="page", mute_output=False))
    assert "--mute-audio" not in args and "--mute-audio" in ignore


def test_fake_capture_device_only_with_page_bridge():
    """With PulseAudio, Chrome must use the real `miva_mic` source; the fake device sends a test beep instead."""
    from miva_config.config import MeetSettings
    from miva_voice.meet.browser import launch_options

    assert "--use-fake-device-for-media-stream" in launch_options(MeetSettings(audio_backend="page"))[0]
    assert "--use-fake-device-for-media-stream" not in launch_options(MeetSettings(audio_backend="pulse"))[0]
