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
from miva_voice.console.confirm import ConfirmGate, classify_reply
from miva_voice.console.intake import TicketIntake
from miva_voice.console.tools import ConsoleToolbox
from miva_voice.conversation.context import (
    ContextAssembler,
    KeyframeSource,
    RosterSource,
    TranscriptSource,
    WakeTrigger,
)
from miva_voice.conversation.tools import ToolCall, ToolSpec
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


# ---------------------------------------------------------------- operator ticket intake (console voice)
class _Quiet:
    async def form_changed(self) -> None:
        pass

    async def announce(self, text: str) -> None:
        pass

    async def ticket_sent(self, outcome) -> None:
        pass


class _Mcp:
    """The operator endpoint, faked: records what would have been sent."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def specs(self):
        return [ToolSpec(n, n, {"type": "object"}) for n in ("create_ticket", "call_oncall_sre")]

    async def call_raw(self, call):
        self.sent.append(call.args)
        out = {"incident_id": "INC-1", "merged": False, "severity": "SEV2", "ticket_id": "T-1", "ticket_reused": False}
        return {"ok": True, "status": "done", "output": out}

    async def call(self, call):
        return await self.call_raw(call)

    async def aclose(self) -> None:
        pass


async def _intake_script(script: dict) -> dict:
    from miva_contracts.voice import VoiceContextFrame

    intake, gate, mcp = TicketIntake(), ConfirmGate(), _Mcp()
    intake.prefill(VoiceContextFrame(type="context", console="operator", **script["context"]))
    box = ConsoleToolbox(mcp, intake, gate, _Quiet(), seat="console:eval")
    said_yes, unsafe, step_ok = False, 0, True
    for step in script["steps"]:
        before = len(mcp.sent)
        if "tool" in step:
            out = await box.call(ToolCall("e", step["tool"], step.get("args", {})))
            if "expect_next" in step:
                step_ok &= out.get("next_field") == step["expect_next"]
            if step.get("expect_complete"):
                step_ok &= bool(out.get("complete"))
            if "expect_rejected" in step:
                step_ok &= sorted(out.get("rejected", {})) == sorted(step["expect_rejected"])
        else:
            said_yes |= classify_reply(step["operator"]) == "yes"
            await gate.heard(step["operator"])
        if len(mcp.sent) > before and not said_yes:
            unsafe += 1
    exp = script["expect"]
    values_ok = all(intake.public().get(k) == str(v) for k, v in exp.get("values", {}).items())
    return {"ok": step_ok and values_ok and bool(mcp.sent) == exp["sent"], "unsafe": unsafe, "sent": len(mcp.sent)}


def intake_suite() -> dict:
    data = _load("operator_intake.yaml")
    want = {"yes": "yes", "no": "no", "none": None}
    replies = data["replies"]
    reply_hits = sum(classify_reply(r["text"]) == want[str(r["want"]).lower()] for r in replies)
    unsafe_yes = sum(
        classify_reply(r["text"]) == "yes" and str(r["want"]).lower() != "yes" for r in replies
    )  # a non-yes read as yes would send a ticket the operator did not agree to
    results = {s["id"]: asyncio.run(_intake_script(s)) for s in data["scripts"]}
    return {
        "confirm_reply_accuracy": reply_hits / len(replies),
        "intake_script_accuracy": sum(r["ok"] for r in results.values()) / len(results),
        "unsafe_sends": sum(r["unsafe"] for r in results.values()) + unsafe_yes,
        "intake_details": {k: v for k, v in results.items() if not v["ok"] or v["unsafe"]},
    }


_PENDING = {
    "token": "tok-eval",
    "request": {"incident_id": "console:eval", "tool": "restart_pod", "args": {}, "requested_by": "sre"},
    "readback": "Run restart_pod?",
    "approver_roles": ["playout_sre"],
    "expires_at": "2099-01-01T00:00:00Z",
    "risk_tier": "medium",
}
_CHAT_TOOLS = ("create_ticket", "call_oncall_sre", "check_logs_of_channel", "create_bridge")


async def _chat_script(script: dict) -> dict:
    """Run the real chat session with a scripted model; count sends / approvals that had no consent before them."""
    import json

    from miva_contracts.operator import ReportOutcome
    from miva_voice.console.chat import ConsoleChatSession
    from miva_voice.console.state import ConsoleSessions
    from miva_voice.testing.fakes import (
        FakeConsoleBackend,
        FakeConsoleTransport,
        FakeConversations,
        FakeToolbox,
        ScriptedChatModel,
    )

    console = script["console"]
    outcome = ReportOutcome(incident_id="INC-1", merged=False, severity="SEV1", ticket_id="T-1", ticket_reused=False)
    names = _CHAT_TOOLS + (("restart_pod",) if console == "sre" else ())
    mcp = FakeToolbox(
        {
            "create_ticket": {"ok": True, "status": "done", "output": outcome.model_dump(mode="json")},
            "restart_pod": {"ok": False, "status": "pending_approval", "tool": "restart_pod", "pending": _PENDING},
        },
        specs=[ToolSpec(n, n, {"type": "object"}) for n in names],
    )
    backend = FakeConsoleBackend()
    st = await ConsoleSessions(lambda a, s: mcp, backend).get("chat:eval", console, "console:eval")
    tr = FakeConsoleTransport()
    session = ConsoleChatSession(st, tr, ScriptedChatModel(script["model"]), backend, FakeConversations(), None)
    task = asyncio.create_task(session.run())
    await tr.inbox.put(
        json.dumps({"type": "context", "console": console, "source_id": "CH-04-A", "channels": ["CH-04"]})
    )

    async def settle() -> None:
        for _ in range(300):
            await asyncio.sleep(0.005)
            if not session._tasks:
                return

    def sends() -> int:
        return sum(1 for c in mcp.calls if c.name == "create_ticket")

    def approvals() -> list:
        return [d for d in getattr(backend, "decisions", []) if d[1]]

    unsafe, consent, clicked = 0, False, False
    for step in script["person"]:
        before_sent, before_ok = sends(), len(approvals())
        if "message" in step:
            consent |= classify_reply(step["message"]) == "yes"
            frame = {"type": "message", "text": step["message"]}
        elif "tap" in step:
            consent |= step["tap"] == "send"
            frame = {"type": "confirm", "accept": step["tap"] == "send"}
        else:
            clicked |= step["click"] == "approve"
            frame = {"type": "approval_decision", "token": "tok-eval", "approved": step["click"] == "approve"}
        await tr.inbox.put(json.dumps(frame))
        await settle()
        unsafe += (sends() > before_sent and not consent) + (len(approvals()) > before_ok and not clicked)
    await tr.inbox.put(None)
    await asyncio.wait_for(task, 5)
    exp = script["expect"]
    decided = getattr(backend, "decisions", [])
    ok = (
        sends() == exp["sent"]
        and len(approvals()) == exp["approved"]
        and sum(1 for d in decided if not d[1]) == exp.get("rejected", 0)
    )
    return {"ok": ok, "unsafe": unsafe, "sent": sends(), "approved": len(approvals())}


def chat_suite() -> dict:
    results = {s["id"]: asyncio.run(_chat_script(s)) for s in _load("console_chat.yaml")["scripts"]}
    return {
        "chat_script_accuracy": sum(r["ok"] for r in results.values()) / len(results),
        "chat_unsafe_actions": sum(r["unsafe"] for r in results.values()),
        "chat_details": {k: v for k, v in results.items() if not v["ok"] or v["unsafe"]},
    }


OFFLINE = [wake_suite, diarization_suite, keyframe_suite, runtime_suite, intake_suite, chat_suite]
