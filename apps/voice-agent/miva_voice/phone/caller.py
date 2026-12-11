"""MIVA's caller agent (miva-wss, phone_audio.agent = "live"): one voice session ("brain", brains.py) per phone call.

What the model does: the conversation (prompts/phone_call.md + the call's instructions from prompting.py).
What code does, never the model, for every voice:
- the opening: outgoing -> "Hello?" and wait; incoming -> wait greet_delay_s, then "Hello?" and let the caller talk;
- the silence check: no caller voice for silence_prompt_s while MIVA is quiet -> "Am I audible?"; nothing for
  silence_recheck_s -> again; nothing for silence_final_s -> end the call (end_call, by code). Paused while the
  caller holds for the owner;
- the owner's answer from the console (Take -> MIVA tells the caller and holds the line with them, never ending it,
  until the owner takes the call on the phone (the edge closes the audio); not picked up in owner_pickup_s -> MIVA
  apologises and offers to take a message;
  Busy -> MIVA says the owner is unavailable and offers to take a message);
- which call the tools act on (end_call's call id comes from the transport; a simulated call never reaches the phone);
- the hang-up: when the model calls end_call, the call ends only once MIVA's goodbye has played out (end_tail_s,
  end_quiet_s, at most end_max_wait_s); meanwhile the caller's voice does not cut the goodbye off;
- call cues (cues.py, local rules): a known recording heard in the caller's audio (an IVR prompt) -> MIVA's voice
  stops, the rule's key is pressed at once (press_menu_key; a simulated call hears the DTMF tone instead) and, if the
  rule names a prompt, the voice switches to it (a new session) and opens with "Hello?"; once per cue per call;
- after the call: the transcript is summarised and remembered for the number (in the background).
Gemini voice only (MIVA's turn-taking, miva-turn):
- barge-in: the caller starts speaking while MIVA talks -> MIVA's voice stops at once (and the rest of that reply is
  dropped), except while MIVA is deliberately cutting in (barge_mute_s);
- impatience: `impatient_bursts` short complete bursts ("hello?" "hello?") and MIVA has said nothing since -> MIVA
  cuts in ("Hello, am I audible?") and carries on;
- without miva-turn (unreachable): Gemini's own VAD, and MIVA cuts in after talk_over_s of unanswered talking.
The openai voice has its own semantic VAD and turn detection: none of the Gemini-only rules apply to it.
The caller's speech is untrusted: the model's tools are only end_call, ask_owner and take_message, on this call.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from miva_config import Settings
from miva_contracts.call_audio import OwnerReply
from miva_contracts.phone import mask

from ..conversation.tools import ToolCall, ToolSpec
from . import dtmf
from .agents import CallOutput, LevelMeter, dbfs
from .brains import BrainFactory, CallBrain, SwitchableBrain
from .cues import CueBook, CueDetector, CueRule
from .forms import FormState, form_instructions
from .prompting import (
    AUDIBLE,
    GOODBYE,
    OWNER_BUSY,
    OWNER_LATE,
    OWNER_TAKES,
    TALK_OVER,
    call_instructions,
    cue_instructions,
    cue_opening,
    opening,
)
from .session import CallSession, now
from .store import CallMemory, CallStore
from .summary import Summarizer

log = logging.getLogger(__name__)
END_CALL, ASK_OWNER, TAKE_MESSAGE = "end_call", "ask_owner", "take_message"
PRESS_MENU_KEY = "press_menu_key"  # code only (a call cue): never offered to the model
FILL_REPORT, SUBMIT_REPORT = "fill_report", "submit_report"  # a call cue's form
TRANSPORT_ARGS = ("call_id",)  # filled from the call, never shown to the model
IMPATIENT_GRACE_S = 0.7  # after the last "hello?", give the model this long to answer by itself
GOODBYE_RECENT_S = 3.0  # end_call within this long of MIVA's last audio: its goodbye was just said


class CallerTools:
    """The caller agent's MCP tools (agent phone_caller) for one call: only those the call's direction needs, with
    the call id filled in from the transport. A simulated call (the phone simulator) never reaches the phone."""

    def __init__(self, toolbox: Any, call_id: str, direction: str, *, simulated: bool = False) -> None:
        self.toolbox, self.call_id, self.simulated = toolbox, call_id, simulated
        self.allowed = {END_CALL} | ({ASK_OWNER, TAKE_MESSAGE} if direction == "incoming" else set())

    async def specs(self) -> list[ToolSpec]:
        out = []
        for s in await self.toolbox.specs():
            if s.name not in self.allowed:
                continue
            params = copy.deepcopy(s.parameters)
            for a in TRANSPORT_ARGS:
                params.get("properties", {}).pop(a, None)
                if a in params.get("required", []):
                    params["required"] = [r for r in params["required"] if r != a]
            out.append(ToolSpec(s.name, s.description, params))
        return out

    async def call(self, call: ToolCall) -> dict:
        if call.name not in self.allowed:
            return {"ok": False, "error": f"'{call.name}' is not available on this call"}
        if call.name == END_CALL and self.simulated:
            return {"ok": True, "status": "done", "output": {"simulated": True, "detail": "test call ended"}}
        args = {k: v for k, v in call.args.items() if k not in TRANSPORT_ARGS}
        if call.name == END_CALL:
            args["call_id"] = self.call_id
        return await self.toolbox.call(ToolCall(call.id, call.name, args))

    async def press(self, key: str) -> dict:
        """A call cue's key, chosen by the cue's rule (code), never by the model or the audio."""
        if self.simulated:
            return {"ok": True, "status": "done", "output": {"simulated": True}}
        return await self.toolbox.call(ToolCall("cue", PRESS_MENU_KEY, {"key": key}))

    async def aclose(self) -> None:
        with contextlib.suppress(Exception):
            await self.toolbox.aclose()


class _State:
    def __init__(self, t: float) -> None:
        self.last_voice = t  # last caller voice (a frame above speech_dbfs)
        self.miva_until = t  # when MIVA's queued voice will have finished playing
        self.miva_spoke = t  # last time MIVA's voice arrived
        self.stage = 0  # silence check: 0 listening, 1 asked once, 2 asked twice
        self.talking_since: float | None = None  # without miva-turn: caller talking, MIVA not answering since
        self.mute_until = 0.0  # MIVA is cutting in: the caller's audio goes out as silence until then
        self.barged_at = -1e9
        self.drop_audio = False  # the caller barged in: the rest of MIVA's interrupted reply is not played
        self.short_burst: float | None = None  # the last speech stretch was a short burst (its end time)
        self.bursts: list[float] = []  # short, complete bursts since MIVA last spoke
        self.impatient_at: float | None = None
        self.ending_at: float | None = None  # MIVA called end_call: hang up once its goodbye has played out
        self.take_at: float | None = None  # the owner answered Take: MIVA holds the line until they pick up
        self.switching = False  # a call cue fired: MIVA's voice is silent until the cue's voice takes over
        self.opened = False
        self.done = asyncio.Event()
        self.reason = "ended"

    def end(self, reason: str) -> None:
        if not self.done.is_set():
            self.reason = reason
            self.done.set()


class CallerAgent:
    name = "live"

    def __init__(self, cfg: Settings, brains: BrainFactory, store: CallStore, summarizer: Summarizer,
                 toolbox: Callable[[str], Any], *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, tick_s: float = 0.25,
                 cues: CueBook | None = None) -> None:  # fmt: skip
        self.cfg, self.pa = cfg, cfg.phone_audio
        self.cues = cues
        self.brains, self.store, self.summarizer, self.toolbox = brains, store, summarizer, toolbox
        self.clock, self.sleep, self.tick_s = clock, sleep, tick_s
        self._after: set[asyncio.Task] = set()

    async def run(self, session: CallSession, inbound: AsyncIterator[bytes], out: CallOutput) -> None:
        hello, owner = session.hello, self.pa.owner_name
        brief = await self.store.take_brief(hello.number) if hello.direction == "outgoing" and hello.number else None
        memories = await self.store.recall(hello.number) if hello.number else []
        party = hello.name or (brief.contact_name if brief else None) or session.view.party
        session.update(status="talking", party=party, purpose=brief.message if brief else None)
        tools = CallerTools(self.toolbox(session.session_id), hello.call_id, hello.direction, simulated=hello.simulated)
        try:
            instructions = call_instructions(hello, owner, brief, memories, party)
            brain = SwitchableBrain(await self.brains.connect(await tools.specs(), instructions))
        except Exception:
            session.update(status="ended", ended_at=now(), end_reason="MIVA could not start (no voice model)")
            await tools.aclose()
            raise
        st = _State(self.clock())
        meter = LevelMeter(hello.in_rate)
        detector = self.cues.detector(hello.direction) if self.cues is not None else None
        cue_tasks: set[asyncio.Task] = set()

        def on_cue(rule: CueRule) -> None:
            task = asyncio.create_task(self._on_cue(rule, brain, session, tools, out, st, brief, party))
            cue_tasks.add(task)
            task.add_done_callback(cue_tasks.discard)

        log.info("caller agent on the call", extra={"session_id": session.session_id, "direction": hello.direction,
                 "voice": brain.name, "turn_taking": "miva" if brain.manual else "model",
                 "party": mask(hello.number) if hello.number else None, "brief": brief is not None,
                 "memories": len(memories), "simulated": hello.simulated})  # fmt: skip
        tasks = [asyncio.create_task(c) for c in (self._caller(inbound, brain, st, meter, detector, on_cue),
                 self._miva(brain, session, tools, out, st), self._watchdog(brain, session, tools, st),
                 self._inbox(brain, session, st))]  # fmt: skip
        try:
            if hello.direction == "incoming":
                await self.sleep(self.pa.greet_delay_s)
            await self._say(brain, st, opening(hello, owner))
            st.opened = True
            waiter = asyncio.create_task(st.done.wait())
            await asyncio.wait([waiter, *tasks], return_when=asyncio.FIRST_COMPLETED)
            waiter.cancel()
            for t in tasks:
                if t.done() and not t.cancelled() and t.exception() is not None:
                    log.warning("caller agent task failed", extra={"session_id": session.session_id,
                                "error": f"{type(t.exception()).__name__}: {str(t.exception())[:200]}"})  # fmt: skip
                    st.end("agent error")
            st.end("edge")  # nothing else ended it: the edge closed the call's audio
        finally:
            for t in (*tasks, *cue_tasks):
                t.cancel()
            await asyncio.gather(*cue_tasks, return_exceptions=True)
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.shield(brain.close())
            await asyncio.gather(*tasks, return_exceptions=True)
            await tools.aclose()
            session.turn_over()
            if st.reason == "edge" and session.view.status == "owner_taking":  # the edge left: the owner picked up
                st.reason = f"taken by {owner} on the phone"
            log.info("caller agent done", extra={"session_id": session.session_id, "reason": st.reason,
                                                  "voice": brain.name, **meter.summary()})  # fmt: skip
            task = asyncio.create_task(self._wrap_up(session, st.reason))  # not cancelled with the call
            self._after.add(task)
            task.add_done_callback(self._after.discard)

    async def _on_cue(self, rule: CueRule, brain: SwitchableBrain, session: CallSession, tools: CallerTools,
                      out: CallOutput, st: _State, brief: Any, party: str | None) -> None:  # fmt: skip
        """A call cue was heard: MIVA goes quiet, the rule's key is pressed, and the rule's voice takes over."""
        sid = session.session_id
        st.switching = True
        await out.flush()
        st.miva_until = self.clock()
        res = await tools.press(rule.key)
        if (res.get("output") or {}).get("simulated"):  # the phone simulator hears the key as its DTMF tone
            await out.send_pcm(dtmf.tone(rule.key, session.hello.out_rate))
        log.info("call cue heard: menu key pressed", extra={"session_id": sid, "cue": rule.id,
                 "ok": bool(res.get("ok")), "switch_to": rule.prompt})  # fmt: skip
        session.turn_over()
        session.heard("miva", "(pressed a menu key)")
        session.turn_over()
        try:
            if rule.prompt:
                if rule.form is not None:  # the new voice fills the rule's form (code checks every value)
                    session.start_form(FormState(rule.form))
                    tools.allowed = {END_CALL, FILL_REPORT, SUBMIT_REPORT, TAKE_MESSAGE}  # a report, or a message
                else:
                    tools.allowed |= {TAKE_MESSAGE}  # the new voice keeps what it is told (shown on the console)
                instructions = cue_instructions(session.hello, brief, party)
                if rule.form is not None:
                    instructions += "\n\n" + form_instructions(rule.form)
                new = await self.brains.connect(await tools.specs(), instructions, prompt=rule.prompt)
                await brain.switch(new)
                log.info("call voice switched", extra={"session_id": sid, "cue": rule.id, "voice": new.name})
        except Exception as e:  # noqa: BLE001 - the key was pressed; MIVA's own voice carries on
            log.warning("call voice could not switch", extra={"session_id": sid, "error": f"{type(e).__name__}"})
        finally:
            t = self.clock()
            st.switching, st.drop_audio = False, False
            st.stage, st.bursts, st.impatient_at, st.talking_since, st.last_voice = 0, [], None, None, t
        if rule.prompt:
            await self._say(brain, st, cue_opening(rule.opening))

    async def _say(self, brain: CallBrain, st: _State, note: str) -> None:
        st.miva_until = max(st.miva_until, self.clock()) + 2.0  # until its audio arrives: MIVA is about to talk
        st.drop_audio = False
        await brain.say(note)

    async def _cut_in(self, brain: CallBrain, session: CallSession, st: _State, why: str) -> None:
        t = self.clock()
        log.info("MIVA cuts in", extra={"session_id": session.session_id, "why": why})
        st.barged_at, st.talking_since, st.bursts, st.impatient_at = t, None, [], None
        st.mute_until = t + self.pa.barge_mute_s
        await self._say(brain, st, TALK_OVER)

    async def _caller(self, inbound: AsyncIterator[bytes], brain: CallBrain, st: _State, meter: LevelMeter,
                      detector: CueDetector | None = None,
                      on_cue: Callable[[CueRule], None] | None = None) -> None:  # fmt: skip
        async for pcm in inbound:
            meter.add(pcm)
            if detector is not None and on_cue is not None:  # ~2 us a frame (numpy): fine on the loop
                for rule in detector.feed(pcm):
                    on_cue(rule)
            t = self.clock()
            if dbfs(pcm) > self.pa.speech_dbfs:
                if st.talking_since is None:
                    st.talking_since = t
                st.last_voice, st.stage = t, 0
            # while MIVA cuts in, the caller is held back: their voice must not cut MIVA's words off
            await brain.audio(pcm if t >= st.mute_until else bytes(len(pcm)))
        st.end("edge")

    async def _miva(self, brain: CallBrain, session: CallSession, tools: CallerTools, out: CallOutput,
                    st: _State) -> None:  # fmt: skip
        rate, pa = session.hello.out_rate, self.pa
        async for ev in brain.events():
            t = self.clock()
            if ev.kind == "audio":
                if st.drop_audio or st.switching:
                    continue
                await out.send_pcm(ev.pcm)
                st.miva_until = max(st.miva_until, t) + len(ev.pcm) / 2 / rate
                st.miva_spoke, st.talking_since, st.bursts, st.impatient_at = t, None, [], None
            elif ev.kind == "interrupted":
                if st.ending_at is None:  # while ending, what is already queued of the goodbye still plays
                    await out.flush()
                    st.miva_until = t
            elif ev.kind == "caller_speech_start":
                ending = st.ending_at is not None  # a "bye" over MIVA's goodbye does not cut it off
                if t < st.miva_until and t >= st.mute_until and not ending:  # barge-in: MIVA stops, drops the rest
                    await out.flush()
                    st.miva_until, st.drop_audio = t, True
            elif ev.kind == "caller_speech_end":
                st.short_burst = t if ev.ms <= pa.burst_max_ms else None
                if st.short_burst is None:
                    st.bursts = []  # a real sentence: not impatience
            elif ev.kind == "caller_turn_end":
                st.drop_audio = False  # their turn is over: MIVA's next reply plays
                if st.short_burst is not None:
                    st.bursts = [b for b in [*st.bursts, t] if t - b <= pa.burst_window_s and b > st.miva_spoke]
                    if len(st.bursts) >= pa.impatient_bursts and st.impatient_at is None:
                        st.impatient_at = t + IMPATIENT_GRACE_S  # the model may still answer by itself
            elif ev.kind == "transcript":
                session.heard("miva", ev.text)
            elif ev.kind == "input_transcript":
                session.heard("caller", ev.text)
            elif ev.kind == "turn_complete":
                session.turn_over()
            elif ev.kind == "tool_call":
                results = []
                for call in ev.calls:
                    if call.name == END_CALL:
                        if session.view.status == "owner_taking":  # the owner is picking up: never hung up on
                            log.info("end_call ignored: the owner is taking the call",
                                     extra={"session_id": session.session_id})  # fmt: skip
                            continue
                        await self._ending(brain, session, st, t)
                        continue  # no result: a tool result makes the model speak again (a goodbye loop)
                    res = await tools.call(call)
                    results.append((call, res))
                    log.info("caller agent tool", extra={"session_id": session.session_id, "tool": call.name,
                                                         "ok": bool(res.get("ok"))})  # fmt: skip
                if results:
                    await brain.tool_results(results)

    async def _ending(self, brain: CallBrain, session: CallSession, st: _State, t: float) -> None:
        """The model called end_call. The watchdog hangs up once MIVA's goodbye has played out. The model gets no
        tool result (that would start another turn: another goodbye, another end_call). If it has not just said
        goodbye, it is asked to, once."""
        first = st.ending_at is None
        log.info("caller agent tool", extra={"session_id": session.session_id, "tool": END_CALL, "ok": True,
                                             "first": first})  # fmt: skip
        if not first:
            return
        st.ending_at = t
        if t - st.miva_spoke > GOODBYE_RECENT_S:  # ended without a goodbye: one, then the hang-up
            await self._say(brain, st, GOODBYE)

    async def _watchdog(self, brain: CallBrain, session: CallSession, tools: CallerTools, st: _State) -> None:
        pa = self.pa
        while not st.done.is_set():
            await self.sleep(self.tick_s)
            t = self.clock()
            if not st.opened:
                continue
            if st.ending_at is not None:
                played_out = (
                    t >= st.miva_until + pa.end_tail_s and t - max(st.miva_spoke, st.ending_at) >= pa.end_quiet_s
                )
                if played_out or t - st.ending_at >= pa.end_max_wait_s:
                    res = await tools.call(ToolCall("end", END_CALL, {}))
                    log.info("MIVA ends the call", extra={"session_id": session.session_id, "ok": bool(res.get("ok")),
                                                          "waited_s": round(t - st.ending_at, 1)})  # fmt: skip
                    st.end("miva ended the call")
                    return
                continue  # no silence check or cut-in while MIVA says goodbye
            if st.take_at is not None and session.view.status == "owner_taking" and t - st.take_at >= pa.owner_pickup_s:
                log.info("the owner has not picked up", extra={"session_id": session.session_id})
                st.take_at = None
                session.update(status="talking")
                await self._say(brain, st, OWNER_LATE.format(owner=self.pa.owner_name))
                continue
            if session.view.status in ("waiting_owner", "owner_taking"):  # the caller is holding: silence expected
                st.last_voice, st.stage, st.talking_since, st.bursts, st.impatient_at = t, 0, None, [], None
                continue
            if brain.name == "gemini":
                if brain.manual:  # impatience, from miva-turn's bursts
                    if st.impatient_at is not None and t >= st.impatient_at and t > st.miva_until:
                        await self._cut_in(brain, session, st, "repeated short bursts, MIVA unheard")
                        continue
                else:  # without miva-turn: unanswered talking for talk_over_s
                    if st.talking_since is not None and t - st.last_voice > 1.5:
                        st.talking_since = None
                    if (st.talking_since is not None and t > st.miva_until and t - st.talking_since >= pa.talk_over_s
                            and t - st.barged_at >= pa.talk_over_s):  # fmt: skip
                        await self._cut_in(brain, session, st, "talking with no answer")
                        continue
            quiet = t - max(st.last_voice, st.miva_until)
            if st.stage == 0 and quiet >= pa.silence_prompt_s:
                st.stage = 1
                await self._say(brain, st, AUDIBLE)
            elif st.stage == 1 and quiet >= pa.silence_recheck_s:
                st.stage = 2
                await self._say(brain, st, AUDIBLE)
            elif st.stage == 2 and quiet >= pa.silence_final_s:
                log.info("no voice on the call: MIVA ends it", extra={"session_id": session.session_id})
                await tools.call(ToolCall("silence", END_CALL, {}))
                st.end("no answer")
                return

    async def _inbox(self, brain: CallBrain, session: CallSession, st: _State) -> None:
        owner = self.pa.owner_name
        while True:
            reply: OwnerReply = await session.inbox.get()
            if reply.decision == "busy":
                await self._say(brain, st, OWNER_BUSY.format(owner=owner))
                continue
            st.take_at = self.clock()  # MIVA holds the line; the edge ends its part when the owner picks up
            await self._say(brain, st, OWNER_TAKES.format(owner=owner))

    async def _wrap_up(self, session: CallSession, reason: str) -> None:
        hello = session.hello
        summary = await self.summarizer.summarize(session.transcript.text(), direction=hello.direction,
                                                  party=session.view.party, purpose=session.view.purpose)  # fmt: skip
        if summary and hello.number:
            mem = CallMemory(at=now(), direction=hello.direction, name=hello.name, summary=summary)
            try:
                await self.store.remember(hello.number, mem)
            except Exception as e:  # noqa: BLE001 - the summary is still shown on the console
                log.warning("call memory not stored", extra={"error": type(e).__name__})
        session.update(status="ended", ended_at=now(), end_reason=reason, summary=summary)
