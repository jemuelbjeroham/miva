"""Console frames both channels share (voice WS /voice and chat WS /chat): what is on screen, Send / Cancel on the
ticket card, a field corrected on the card, and Approve / Reject on an approval card.

These are the person's own taps, so they act directly (code, not the model):
- context      -> `ConsoleState.frame` + ticket form prefill (the alarms are UNTRUSTED data, never a grant)
- confirm      -> the ConfirmGate (Send = the person's confirmation) or cancel the form
- form_edit    -> the intake (code-checked), then the model is told the form changed
- approval_decision -> ConsoleApprovals (the only way anything is approved: speech or chat text never approve)
The channel supplies how to tell its model something (`note_model`) and how MIVA says something now (`announce`).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, Protocol

from miva_contracts.voice import (
    VoiceApprovalDecisionFrame,
    VoiceConfirmFrame,
    VoiceContextFrame,
    VoiceFormEditFrame,
)
from miva_observability import get_logger

from .state import ConsoleState

log = get_logger(__name__)
Spawn = Callable[[Coroutine[Any, Any, Any], str], None]


class ControlHooks(Protocol):
    async def form_changed(self) -> None: ...
    async def announce(self, text: str) -> None: ...


class ConsoleControls:
    def __init__(
        self,
        state: ConsoleState,
        hooks: ControlHooks,
        spawn: Spawn,
        note_model: Callable[[str], Awaitable[None]],
    ) -> None:
        self.state, self.hooks, self.spawn, self.note_model = state, hooks, spawn, note_model

    async def handle(self, frame: object) -> bool:
        """Act on a shared frame. False: not one of these (the channel handles it)."""
        st = self.state
        if isinstance(frame, VoiceContextFrame):
            before = dict(st.intake.values)
            st.frame = frame
            st.intake.prefill(frame)
            log.info("console context", extra={"source_id": frame.source_id, "alarms": len(frame.alarms)})
            if st.intake.values != before:
                await self.hooks.form_changed()
            return True
        if isinstance(frame, VoiceApprovalDecisionFrame):
            log.info("approval clicked on the console", extra={"approved": frame.approved})
            self.spawn(st.approvals.decide(frame.token, frame.approved), "console-approval")
            return True
        if isinstance(frame, VoiceConfirmFrame):
            self.spawn(self.tapped(frame.accept), "console-confirm")
            return True
        if isinstance(frame, VoiceFormEditFrame):
            out = st.intake.edit(frame.field, frame.value)
            if st.intake.status == "confirming":
                st.toolbox.arm_ticket()
            log.info("form edited on the card", extra={"field": frame.field, "rejected": bool(out.get("rejected"))})
            await self.hooks.form_changed()
            note = f"The operator corrected '{frame.field}' on the form card. The form is now attached."
            await self.note_model(note + "\n" + json.dumps(out.get("form", {})))
            return True
        return False

    async def tapped(self, accept: bool) -> None:
        """Send (accept) or Cancel on the ticket card."""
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
        await self.hooks.form_changed()
        await self.hooks.announce("The operator cancelled the ticket on the form card. Acknowledge briefly.")
