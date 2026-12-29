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


def test_vad_splits_long_speech_at_a_breath_pause_and_caps_it_without_dropping_audio(at):
    """Steady sound above the threshold (a fan, a shared video) once held one segment open 38 s, so the wake word in
    it came 38 s late. After split_after the segment ends at the first breath-pause; at the max regardless."""
    quiet = to_pcm(to_float(tone(220, 0.1)) * 0.05)  # ~26 dB under the speech, still above -45 dBFS
    seg = VadSegmenter(EnergyVad(-45), split_after_ms=6_000, max_segment_ms=15_000)
    audio = tone(220, 7.0) + quiet + tone(220, 40.0)
    events = [e for c in chunks(audio, at(0)) for e in seg.feed(c)]
    ends = [e.segment for e in events if isinstance(e, SegmentEnded)]
    starts = [e.segment for e in events if isinstance(e, SegmentStarted)]
    assert abs((ends[0].end - at(7.0)).total_seconds()) < 0.1, "split at the pause after 6 s"
    assert all((s.end - s.start).total_seconds() <= 15.05 for s in ends)
    assert len(ends) >= 3 and len(starts) == len(ends) + 1
    assert all(b.start == a.end for a, b in zip(ends, starts[1:], strict=False)), "no gap: no audio is dropped"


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
