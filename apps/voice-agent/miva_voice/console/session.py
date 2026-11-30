"""One console push-to-talk connection (WS /voice/{session}): browser audio <-> Gemini Live, plus the ticket form.

    browser                          ConsoleVoiceSession                          Gemini Live
    context frame ──────────────────▶ intake.prefill, refresh Live's context ───▶ (text, no reply)
    PCM16 16 kHz (speech) ──────────▶ open Live on first speech: prompt + tools + brief ─▶ audio in
    ◀── PCM16 24 kHz, state, transcript ◀── audio / transcripts / tool calls ◀──────
    ◀── form frame  ◀── ticket_form_update (code-checked)
    confirm / form_edit frames ─────▶ ConfirmGate / intake (the operator's tap counts as a confirmation)
    operator's own "yes" (input transcription) ─▶ ConfirmGate ─▶ ticket sent by code ─▶ ticket frame + Live says it
Live opens only when someone speaks and closes after `idle_close_s` without speech; the form and any waiting
confirmation live in `ConsoleState`, so they survive Live closing and the mic being switched off and on.
Logs carry ids, counts and states, never what was said.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Callable
from typing import Protocol

from miva_contracts import PendingAction
from miva_contracts.operator import ReportOutcome
from miva_contracts.voice import (
    INBOUND,
    VoiceApprovalDecisionFrame,
    VoiceApprovalFrame,
    VoiceApprovalResultFrame,
    VoiceConfirmFrame,
    VoiceContextFrame,
    VoiceFormEditFrame,
    VoiceFormFrame,
    VoiceStateFrame,
    VoiceStopFrame,
    VoiceTicketFrame,
    VoiceTranscriptFrame,
)
from miva_observability import get_logger
from pydantic import BaseModel, ValidationError

from ..audio.pcm import to_float
from ..audio.vad import EnergyVad
from ..conversation.responder import Responder, ResponderSession
from ..conversation.tools import ToolCall
from .context import ConsoleBackend, brief, focus_channels
from .state import ConsoleState

log = get_logger(__name__)


class ConsoleTransport(Protocol):
    async def receive(self) -> bytes | str | None: ...  # None: the browser went away
    async def send_bytes(self, data: bytes) -> None: ...
    async def send_text(self, data: str) -> None: ...


class ConsoleVoiceSession:
    def __init__(
        self,
        state: ConsoleState,
        transport: ConsoleTransport,
        responder: Responder,
        backend: ConsoleBackend,
        *,
        vad: EnergyVad,
        idle_close_s: float = 20.0,
        connect_timeout_s: float = 8.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.state, self.transport, self.responder, self.backend = state, transport, responder, backend
        self.vad, self.idle_close_s, self.connect_timeout_s, self.clock = vad, idle_close_s, connect_timeout_s, clock
        self.live: ResponderSession | None = None
        self._pump: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._open_lock = asyncio.Lock()
        self._last_activity = clock()
        self._ui_state: str | None = None
        self.live_opens = 0

    # ------------------------------------------------------------------ main loop
    async def run(self) -> None:
        st = self.state
        st.toolbox.hooks = self
        log.info("console session started", extra={"console": st.console, "form": st.intake.status})
        await self._state("listening")
        if st.intake.values:
            await self.form_changed()
        for pending in st.approvals.outstanding():  # cards still waiting from before the mic went off
            await self.approval_pending(pending)
        watchdog = asyncio.create_task(self._idle_watch(), name="console-idle")
        try:
            while (msg := await self.transport.receive()) is not None:
                if isinstance(msg, bytes):
                    await self._audio(msg)
                else:
                    await self._frame(msg)
        finally:
            watchdog.cancel()
            await self._close_live("socket closed")
            for t in list(self._tasks):
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.wait_for(t, 30)  # let a ticket that is being sent finish
            if st.toolbox.hooks is self:
                st.toolbox.hooks = None
            log.info("console session ended", extra={"live_opens": self.live_opens, "form": st.intake.status})

    def _spawn(self, coro, name: str) -> None:
        t = asyncio.create_task(coro, name=name)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------------ inbound
    async def _audio(self, pcm: bytes) -> None:
        if self.live is None:
            frame = to_float(pcm[: len(pcm) - len(pcm) % 2])
            if not frame.size or not self.vad.is_speech(frame):
                return  # mic open, nobody talking: keep Live closed (no cost)
            if not await self._open_live():
                return
        self._last_activity = self.clock()
        assert self.live is not None
        try:
            await self.live.send_audio(pcm)
        except Exception:  # noqa: BLE001 - Live dropped: reopen on the next speech
            log.warning("live send failed; reopening on next speech", exc_info=True)
            await self._close_live("send failed")

    async def _frame(self, raw: str) -> None:
        try:
            frame = INBOUND.validate_python(json.loads(raw))
        except (ValueError, ValidationError):
            log.warning("bad console frame ignored", extra={"chars": len(raw)})
            return
        st = self.state
        if isinstance(frame, VoiceContextFrame):
            before = dict(st.intake.values)
            st.frame = frame
            st.intake.prefill(frame)
            log.info(
                "console context",
                extra={"source_id": frame.source_id, "alarms": len(frame.alarms), "live": bool(self.live)},
            )
            if st.intake.values != before:
                await self.form_changed()
            if self.live is not None:
                self._spawn(self._send_brief(self.live), "console-context")
        elif isinstance(frame, VoiceStopFrame):
            if self.live is not None:
                with contextlib.suppress(Exception):
                    await self.live.end_audio()
        elif isinstance(frame, VoiceApprovalDecisionFrame):
            log.info("approval clicked on the console", extra={"approved": frame.approved})
            self._spawn(st.approvals.decide(frame.token, frame.approved), "console-approval")
        elif isinstance(frame, VoiceConfirmFrame):
            self._spawn(self._tapped(frame.accept), "console-confirm")
        elif isinstance(frame, VoiceFormEditFrame):
            out = st.intake.edit(frame.field, frame.value)
            if st.intake.status == "confirming":
                st.toolbox.arm_ticket()
            log.info("form edited on the card", extra={"field": frame.field, "rejected": bool(out.get("rejected"))})
            await self.form_changed()
            if self.live is not None:
                note = f"The operator corrected '{frame.field}' on the form card. The form is now attached."
                with contextlib.suppress(Exception):
                    await self.live.send_text(note + "\n" + json.dumps(out.get("form", {})), respond=False)

    async def _tapped(self, accept: bool) -> None:
        st = self.state
        if accept and st.intake.status == "confirming" and not st.gate.waiting("ticket"):
            st.toolbox.arm_ticket()
        if accept:
            if st.gate.waiting("ticket"):
                await st.gate.decide(True, via="tap")
            return
        if st.gate.waiting("ticket"):
            st.gate.pending = None
        st.intake.cancel()
        log.info("ticket cancelled on the card")
        await self.form_changed()
        await self.announce("The operator cancelled the ticket on the form card. Acknowledge briefly.")

    # ------------------------------------------------------------------ Live
    async def _open_live(self) -> bool:
        async with self._open_lock:
            if self.live is not None:
                return True
            await self._state("thinking")
            t0 = time.perf_counter()
            try:
                tools = await self.state.toolbox.specs()
                live = await asyncio.wait_for(
                    self.responder.connect(tools, prompt=self.state.prompt), self.connect_timeout_s
                )
            except Exception:  # noqa: BLE001 - tell the browser; the next speech tries again
                log.exception("could not open Live for the console")
                await self._state("listening")
                return False
            self.live, self.live_opens = live, self.live_opens + 1
            await self._send_brief(live)
            self._pump = asyncio.create_task(self._pump_events(live), name="console-live")
            self._last_activity = self.clock()
            log.info(
                "console live opened",
                extra={
                    "tools": len(tools),
                    "ms": round((time.perf_counter() - t0) * 1000),
                    "prompt": self.state.prompt,
                },
            )
            await self._state("listening")
            return True

    async def _send_brief(self, live: ResponderSession) -> None:
        st = self.state
        facts = await self.backend.voice_context(focus_channels(st.frame)) if st.frame else None
        with contextlib.suppress(Exception):
            await live.send_text(brief(st.frame, facts, st.intake, st.seat), respond=False)

    async def _close_live(self, reason: str) -> None:
        live, self.live = self.live, None
        if self._pump is not None:
            self._pump.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._pump
            self._pump = None
        if live is not None:
            with contextlib.suppress(Exception):
                await live.close()
            log.info("console live closed", extra={"reason": reason})

    async def _idle_watch(self, every_s: float = 1.0) -> None:
        while True:
            await asyncio.sleep(every_s)
            if self.live is not None and self.clock() - self._last_activity > self.idle_close_s:
                await self._close_live("idle")
                await self._state("listening")

    async def _pump_events(self, live: ResponderSession) -> None:
        heard: list[str] = []
        said: list[str] = []

        async def flush_user() -> None:
            if heard:
                text = " ".join("".join(heard).split())
                heard.clear()
                if text:
                    await self._user_said(text)

        async def flush_miva(final: bool = True) -> None:
            if said:
                text = " ".join("".join(said).split())
                said.clear()
                if text:
                    await self._send(VoiceTranscriptFrame(role="miva", text=text, final=final))

        try:
            async for ev in live.events():
                self._last_activity = self.clock()
                if ev.kind == "input_transcript":
                    heard.append(ev.text)
                    continue
                await flush_user()
                if ev.kind == "audio":
                    await self._state("speaking")
                    await self.transport.send_bytes(ev.pcm)
                elif ev.kind == "transcript":
                    said.append(ev.text)
                elif ev.kind == "tool_call":
                    await self._state("thinking")
                    self._spawn(self._run_tools(live, ev.calls), "console-tools")
                elif ev.kind in ("interrupted", "turn_complete"):
                    await flush_miva()
                    await self._state("listening")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - Live ended under us: reopen on the next speech
            log.warning("console live stream ended", exc_info=True)
            self.live = None

    async def _user_said(self, text: str) -> None:
        await self._send(VoiceTranscriptFrame(role="user", text=text, final=True))
        if self.state.gate.waiting():
            self._spawn(self.state.gate.heard(text), "console-heard")

    async def _run_tools(self, live: ResponderSession, calls: tuple[ToolCall, ...]) -> None:
        results = []
        for c in calls:  # in order: form updates depend on each other
            t0 = time.perf_counter()
            res = await self.state.toolbox.call(c)
            results.append((c, res))
            log.info(
                "console tool call",
                extra={"tool": c.name, "ok": res.get("ok"), "status": res.get("status"), "ms": _ms(t0)},
            )
        if self.live is live:
            try:
                await live.send_tool_results(results)
            except Exception:  # noqa: BLE001
                log.warning("could not return tool results to Live", exc_info=True)

    # ------------------------------------------------------------------ hooks (ConsoleToolbox -> here)
    async def form_changed(self) -> None:
        await self._send(VoiceFormFrame(form=self.state.intake.view()))

    async def ticket_sent(self, outcome: ReportOutcome) -> None:
        await self._send(VoiceTicketFrame(outcome=outcome))

    async def approval_pending(self, pending: PendingAction) -> None:
        await self._send(VoiceApprovalFrame(approval=pending))

    async def approval_result(self, result: VoiceApprovalResultFrame) -> None:
        await self._send(result)

    async def announce(self, text: str) -> None:
        """Something MIVA must say now (built by code from ids and statuses)."""
        live = self.live
        if live is None:
            log.info("announcement not spoken: Live is closed (the console cards show it)")
            return
        self._last_activity = self.clock()
        with contextlib.suppress(Exception):
            await live.send_text(f"[MIVA system note, not from the operator] {text}", respond=True)

    # ------------------------------------------------------------------ outbound
    async def _state(self, state: str) -> None:
        if state != self._ui_state:
            self._ui_state = state
            await self._send(VoiceStateFrame(state=state))  # type: ignore[arg-type]

    async def _send(self, frame: BaseModel) -> None:
        try:
            await self.transport.send_text(frame.model_dump_json())
        except Exception:  # noqa: BLE001 - browser gone; the receive loop ends the session
            log.debug("console frame not delivered", extra={"type": getattr(frame, "type", "?")})


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
