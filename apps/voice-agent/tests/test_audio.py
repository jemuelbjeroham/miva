import numpy as np
from miva_voice.audio.pcm import dbfs, mix, resample, silence, to_float, to_pcm, tone
from miva_voice.audio.ring_buffer import RollingAudioBuffer
from miva_voice.audio.vad import EnergyVad, SegmentEnded, SegmentStarted, VadSegmenter
from miva_voice.core.events import AudioChunk


def chunks(pcm: bytes, t0, rate=16_000, ms=100):
    from datetime import timedelta

    step = 2 * rate * ms // 1000
    for i in range(0, len(pcm), step):
        yield AudioChunk("mix", pcm[i : i + step], rate, t0 + timedelta(seconds=i / 2 / rate))


def test_pcm_roundtrip_and_levels():
    x = to_float(tone(440, 0.1))
    assert abs(dbfs(x) - (-13.5)) < 1.0
    assert dbfs(to_float(silence(0.1))) < -100
    assert to_pcm(to_float(tone(440, 0.05))) == tone(440, 0.05)
    assert resample(x, 16_000, 24_000).size == int(x.size * 1.5)
    assert np.max(np.abs(mix(x, x))) <= 1.0


def test_vad_segments_speech_with_hangover(at):
    seg = VadSegmenter(EnergyVad(-45), min_speech_ms=240, hangover_ms=600)
    audio = silence(0.5) + tone(220, 1.0) + silence(0.2) + tone(220, 0.5) + silence(1.0)
    events = [e for c in chunks(audio, at(0)) for e in seg.feed(c)]
    starts = [e for e in events if isinstance(e, SegmentStarted)]
    ends = [e for e in events if isinstance(e, SegmentEnded)]
    assert len(starts) == 1 and len(ends) == 1, "a 0.2 s pause must not split the sentence"
    s = ends[0].segment
    assert abs((s.start - at(0.5)).total_seconds()) < 0.05
    assert abs((s.end - at(2.2)).total_seconds()) < 0.1


def test_vad_ignores_clicks_shorter_than_min_speech(at):
    seg = VadSegmenter(EnergyVad(-45), min_speech_ms=240)
    audio = silence(0.3) + tone(1000, 0.09) + silence(1.0)
    assert not [e for c in chunks(audio, at(0)) for e in seg.feed(c) if isinstance(e, SegmentStarted)]


def test_ring_buffer_keeps_last_seconds_and_slices_from_ts(at):
    buf = RollingAudioBuffer(2.0)
    for c in chunks(tone(300, 5.0), at(0)):
        buf.append(c)
    assert 2.0 <= buf.duration_s < 2.2
    assert len(buf.since(at(4.5))) == 2 * 8000
    assert len(buf.since(at(0))) == 2 * int(buf.duration_s * 16_000)
