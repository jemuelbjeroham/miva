import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from miva_voice.core.topics import KEYFRAME, SHARE, UTTERANCE
from miva_voice.keyframes.capture import KeyframeCapture
from miva_voice.keyframes.detector import ChangeDetector, distance, phash, signature
from miva_voice.keyframes.frames import Frame
from miva_voice.keyframes.redactor import RegionBlurRedactor
from miva_voice.keyframes.store import KeyframeStore
from miva_voice.keyframes.tagger import KeyframeTagger
from miva_voice.testing.fakes import ScriptedFrameSource
from miva_voice.testing.images import cursor, jitter, slide, with_log_lines


def test_phash_separates_slides_but_not_jitter():
    a, b = slide(1), slide(2)
    assert phash(a) - phash(jitter(a)) <= 2
    assert phash(a) - phash(b) > 8


def test_same_template_slides_and_new_text_are_changes_but_cursor_is_not():
    det = ChangeDetector()
    a = signature(slide(5))
    assert det._changed(distance(a, signature(slide(7)))), "pHash alone (<= 8 bits) would miss this"
    assert det._changed(distance(a, signature(with_log_lines(slide(5), 3))))
    assert not det._changed(distance(a, signature(cursor(slide(5), 300, 300))))
    assert not det._changed(distance(a, signature(jitter(slide(5), 3))))


def _run(det, images, step_s=0.5):
    saved, t = [], 0.0
    for img in images:
        d = det.observe(Frame(img, None), t)  # type: ignore[arg-type]
        if d.save:
            saved.append((t, d.reason))
        t += step_s
    return saved


def test_settles_before_saving_and_skips_transitions():
    det = ChangeDetector(threshold=8, settle_frames=3, min_interval_s=0)
    seq = [slide(1)] * 3 + [slide(5, scroll=s) for s in (0, 40, 80)] + [slide(2)] * 3
    saved = _run(det, seq)
    assert [r for _, r in saved] == ["share start", "changed"], "mid-scroll frames must not be saved"


def test_unchanged_screen_saves_once():
    det = ChangeDetector(settle_frames=2, min_interval_s=0)
    assert len(_run(det, [slide(1)] + [jitter(slide(1))] * 10)) == 1


def test_rate_limit_keeps_final_state():
    det = ChangeDetector(settle_frames=1, min_interval_s=3.0)
    saved = _run(det, [slide(1), slide(2), slide(3)] + [slide(3)] * 8, step_s=0.5)
    assert saved[0][0] == 0.0 and len(saved) == 2 and saved[1][0] >= 3.0, "slide 3 saved once the interval passed"


async def test_store_latest_nearest_tag_purge(tmp_path, clock):
    store = KeyframeStore(tmp_path, "MEET-1", retention_hours=1)
    refs = []
    for i in range(4):
        refs.append(store.save(Frame(slide(i), clock.now(), "Asha Rao"), f"h{i}"))
        clock.advance(10)
    assert [r.id for r in store.latest(3)] == [r.id for r in refs[1:]]
    assert store.nearest(refs[2].ts + timedelta(seconds=5)).id == refs[2].id
    store.tag(refs[1].id)
    assert store.latest(3)[0].tagged
    assert store.purge(clock.now() + timedelta(hours=2)) == 4 and not list(tmp_path.glob("*/*.jpg"))


async def test_export_is_redacted(tmp_path, clock):
    store = KeyframeStore(tmp_path, "MEET-1")
    ref = store.save(Frame(slide(1), clock.now()), "h")
    raw = await asyncio.to_thread(Path(ref.path).read_bytes)
    out = await store.load_for_export(ref, RegionBlurRedactor([(0, 0, 1, 0.3)]))
    assert out != raw and out[:2] == b"\xff\xd8"


async def test_capture_tracks_share_start_stop(tmp_path, bus, clock):
    frames = [None] + [Frame(slide(1), clock.now(), "Asha Rao")] * 3 + [None, None]
    store = KeyframeStore(tmp_path, "MEET-1")
    cap = KeyframeCapture(
        ScriptedFrameSource(frames),
        ChangeDetector(settle_frames=3, min_interval_s=0),
        store,
        bus,
        clock,
        ThreadPoolExecutor(1),
    )
    share, saved = bus.subscribe(SHARE), bus.subscribe(KEYFRAME)
    for _ in frames:
        await cap.step()
    assert [(await share.get(1)).active, (await share.get(1)).active] == [True, False]
    assert (await saved.get(1)).ref.presenter == "Asha Rao"


async def test_tagger_marks_keyframe_on_cue(tmp_path, bus, clock):
    from miva_contracts import Speaker, Utterance
    from miva_voice.core.events import UtteranceEvent

    store = KeyframeStore(tmp_path, "MEET-1")
    ref = store.save(Frame(slide(1), clock.now()), "h")
    tagger = KeyframeTagger(bus.subscribe(UTTERANCE), store)
    task = asyncio.create_task(tagger.run())
    bus.publish(
        UTTERANCE,
        UtteranceEvent(
            Utterance(
                ts=clock.now() + timedelta(seconds=3),
                speaker=Speaker.unknown(),
                text="look at this graph, side B drops",
            )
        ),
    )
    await asyncio.sleep(0.01)
    assert store.latest(1)[0].tagged and store.latest(1)[0].id == ref.id
    task.cancel()


async def test_tagger_ignores_miva_describing_the_screen(tmp_path, bus, clock):
    from miva_contracts import Speaker, Utterance
    from miva_voice.core.events import UtteranceEvent

    store = KeyframeStore(tmp_path, "MEET-1")
    store.save(Frame(slide(1), clock.now()), "h")
    task = asyncio.create_task(KeyframeTagger(bus.subscribe(UTTERANCE), store).run())
    text = "On the screen you can see side B drops"
    bus.publish(UTTERANCE, UtteranceEvent(Utterance(speaker=Speaker.miva(), text=text, source="miva")))
    await asyncio.sleep(0.01)
    assert not store.latest(1)[0].tagged, "only people point at the screen"
    task.cancel()


@pytest.mark.parametrize("n", [0, 1, 3])
def test_latest_n_bounds(tmp_path, clock, n):
    store = KeyframeStore(tmp_path, "MEET-1")
    for i in range(2):
        store.save(Frame(slide(i), clock.now()), "h")
    assert len(store.latest(n)) == min(n, 2)
