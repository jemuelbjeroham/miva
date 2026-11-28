"""Offline eval suites. Each returns a dict of metrics (and details for the report)."""

from __future__ import annotations

import asyncio
import statistics
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml
from miva_config import settings
from miva_contracts import Speaker
from miva_voice.conversation.context import (
    ContextAssembler,
    KeyframeSource,
    RosterSource,
    TranscriptSource,
    WakeTrigger,
)
from miva_voice.conversation.wake import WakeWordDetector
from miva_voice.core.bus import EventBus
from miva_voice.core.events import Participant, RosterSnapshot
from miva_voice.diarization.attributor import SpeakerAttributor
from miva_voice.diarization.directory import PeopleDirectory
from miva_voice.diarization.identity import IdentityResolver
from miva_voice.diarization.post_call import DiarizedSegment, map_labels
from miva_voice.diarization.roster import RosterState
from miva_voice.diarization.timeline import IntervalTimeline
from miva_voice.keyframes.detector import ChangeDetector, signature
from miva_voice.keyframes.frames import Frame
from miva_voice.keyframes.redactor import NoopRedactor
from miva_voice.keyframes.store import KeyframeStore
from miva_voice.testing.images import cursor, jitter, slide, with_log_lines
from miva_voice.transcript.ledger import TranscriptLedger

DATA = Path(__file__).resolve().parents[1] / "datasets"
T0 = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)


def _at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def _load(name: str):
    return yaml.safe_load((DATA / name).read_text())


# ---------------------------------------------------------------- wake words
def wake_suite() -> dict:
    det = WakeWordDetector(settings().conversation.wake_words)
    tp = fp = fn = tn = 0
    misses = []
    for case in _load("wake_words.yaml"):
        got = det.match(case["text"]) is not None
        tp += got and case["wake"]
        fp += got and not case["wake"]
        fn += (not got) and case["wake"]
        tn += (not got) and not case["wake"]
        if got != case["wake"]:
            misses.append(case["text"])
    return {"wake_precision": tp / max(1, tp + fp), "wake_recall": tp / max(1, tp + fn), "_wake_misses": misses}


# ---------------------------------------------------------------- diarization
def _timeline(spans) -> IntervalTimeline:
    edges = sorted({t for s, e, _ in spans for t in (s, e)})
    tl = IntervalTimeline()
    for t in edges:
        tl.observe(_at(t), frozenset(i for s, e, ids in spans if s <= t < e for i in ids))
    return tl


def diarization_suite() -> dict:
    data = _load("diarization.yaml")
    roster = RosterState()
    roster.update(
        RosterSnapshot(T0, tuple(Participant(p["id"], p["name"], is_self=p.get("self", False)) for p in data["roster"]))
    )
    directory = PeopleDirectory.from_file(settings().policy_dir / "people.yaml")
    resolver = IdentityResolver(directory, meeting_domain_restricted=True)
    correct = unsafe = 0
    wrong = []
    for c in data["cases"]:
        tracks = _timeline(c["tracks"]) if c.get("tracks") else None
        a = SpeakerAttributor(_timeline(c["spans"]), roster, resolver, tracks=tracks)
        got = a.attribute(_at(c["segment"][0]), _at(c["segment"][1]))
        name = "unknown" if got.speaker.speaker_id == Speaker.unknown().speaker_id else got.speaker.display_name
        correct += name == c["expect"]
        unsafe += bool(c.get("unsafe")) and name != "unknown"
        if name != c["expect"]:
            wrong.append({"id": c["id"], "got": name, "expect": c["expect"], "reason": got.reason})
    pc = data["post_call"]
    segs = [DiarizedSegment(lb, s, e, "") for lb, s, e in pc["segments"]]
    labels = map_labels(segs, _timeline(pc["spans"]), T0)
    pc_ok = sum(labels[k].participant_id == v for k, v in pc["expect"].items())
    return {
        "attribution_accuracy": correct / len(data["cases"]),
        "unsafe_attributions": unsafe,
        "post_call_label_accuracy": pc_ok / len(pc["expect"]),
        "_attribution_errors": wrong,
    }


# ---------------------------------------------------------------- keyframes
def _frames(spec):
    for kind, n, count in spec:
        for i in range(count):
            if kind == "none":
                yield None, None
            elif kind == "slide":
                yield slide(n), n
            elif kind == "jitter":
                yield jitter(slide(n), 1 + i % 3), n
            elif kind == "scroll":
                yield slide(n, scroll=30 * (i + 1)), -1
            elif kind == "text":
                yield with_log_lines(slide(n), 3), 100 + n
            elif kind == "cursor":
                yield cursor(slide(n), 200 + 40 * i, 300), n


def keyframe_suite() -> dict:
    k = settings().keyframes
    tp = fp = fn = transitions = 0
    details = []
    for seq in _load("keyframes.yaml")["sequences"]:
        det = ChangeDetector(
            threshold=k.phash_threshold,
            color_threshold=k.color_threshold,
            fine_ratio=k.fine_change_ratio,
            settle_frames=k.settle_frames,
            min_interval_s=k.min_interval_s,
        )
        saved, t = [], 0.0
        for img, label in _frames(seq["frames"]):
            if img is None:
                det.reset()
            else:
                d = det.observe(Frame(img, _at(t)), t, signature(img))
                if d.save:
                    saved.append(label)
            t += 0.5
        transitions += sum(1 for s in saved if s == -1)
        exp = list(seq["expect"])
        hits = sum(1 for s in saved if s in exp and (exp.remove(s) or True))
        tp += hits
        fp += len(saved) - hits
        fn += len(exp)
        details.append({"id": seq["id"], "saved": saved, "expect": seq["expect"]})
    return {
        "keyframe_precision": tp / max(1, tp + fp),
        "keyframe_recall": tp / max(1, tp + fn),
        "transition_frames_saved": transitions,
        "_keyframes": details,
    }


# ---------------------------------------------------------------- context latency + idle cost
class _Slow:
    name = "incident"

    async def fetch(self, trigger, ctx):
        await asyncio.sleep(2)


async def _latency() -> dict:
    cfg = settings()
    with tempfile.TemporaryDirectory() as d:
        store = KeyframeStore(Path(d), "EVAL")
        for i in range(6):
            store.save(Frame(slide(i), T0 + timedelta(seconds=i)), f"h{i}")
        ledger = TranscriptLedger(EventBus())
        from miva_contracts import Utterance

        for i in range(400):
            ledger.append(Utterance(ts=T0 + timedelta(seconds=i * 0.3), speaker=Speaker.unknown(), text=f"line {i}"))
        roster = RosterState()
        fast = [
            TranscriptSource(ledger, cfg.conversation.recent_transcript_s),
            KeyframeSource(store, NoopRedactor(), cfg.keyframes.send_latest_n),
            RosterSource(roster),
        ]
        trigger = WakeTrigger(T0 + timedelta(seconds=120), "x", "q")
        out = {}
        for key, sources in (("context_fast_p95_ms", fast), ("context_p95_ms", [*fast, _Slow()])):
            asm = ContextAssembler(sources, budget_ms=cfg.conversation.context_budget_ms)
            times = []
            for _ in range(15):
                ctx = await asm.assemble(trigger)
                times.append(ctx.assembled_ms)
            out[key] = statistics.quantiles(times, n=20)[-1]
        out["context_keyframes"] = len(ctx.keyframes)
        return out


async def _idle() -> dict:
    from miva_voice.audio.pcm import silence, tone
    from miva_voice.audio.ring_buffer import RollingAudioBuffer
    from miva_voice.conversation.controller import ConversationController
    from miva_voice.conversation.state import ConversationStateMachine
    from miva_voice.core.clock import FakeClock
    from miva_voice.core.events import AudioChunk, PartialTranscript
    from miva_voice.core.topics import AUDIO_MIX, PARTIAL, UTTERANCE
    from miva_voice.testing.fakes import FakeAudioOut, FakeResponder

    bus, clock, responder = EventBus(), FakeClock(), FakeResponder()
    ledger = TranscriptLedger(bus)
    ctl = ConversationController(
        partials=bus.subscribe(PARTIAL),
        utterances=bus.subscribe(UTTERANCE),
        audio=bus.subscribe(AUDIO_MIX),
        buffer=RollingAudioBuffer(30),
        wake=WakeWordDetector(settings().conversation.wake_words),
        state=ConversationStateMachine(clock),
        assembler=ContextAssembler([]),
        responder=responder,
        audio_out=FakeAudioOut(),
        clock=clock,
    )
    tasks = [asyncio.create_task(f()) for f in (ctl.run_audio, ctl.run_partials, ctl.run_utterances)]
    for case in _load("wake_words.yaml"):
        if not case["wake"]:
            bus.publish(PARTIAL, PartialTranscript("S", case["text"], clock.now()))
            ledger.append(__import__("miva_contracts").Utterance(speaker=Speaker.unknown(), text=case["text"]))
    for i in range(50):
        bus.publish(AUDIO_MIX, AudioChunk("mix", (tone(200, 0.1) if i % 2 else silence(0.1)), 16_000, clock.now()))
    await asyncio.sleep(0.05)
    for t in tasks:
        t.cancel()
    return {"idle_live_connects": len(responder.sessions)}


def runtime_suite() -> dict:
    async def both():
        return {**await _latency(), **await _idle()}

    return asyncio.run(both())


OFFLINE = [wake_suite, diarization_suite, keyframe_suite, runtime_suite]
