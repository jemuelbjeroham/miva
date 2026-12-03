"""Per-console state that outlives one Live session or one socket: the ticket form, a waiting confirmation, the
latest console context and the agent's tools. Kept per browser session id for `operator.session_ttl_s`.

Profiles: the operator console and the SRE console get their own prompts (voice and chat) and their own MCP
endpoint (agent), so policies/tool_access.yaml decides what each may call, by voice or by chat alike. A chat
conversation gets its own state (key `chat:<conversation id>`), built exactly like a voice session's.
Until console seats sign in, the profile follows the console page. Every SRE action waits for the console's
approval card (policies/tool_access.yaml `approval: {actions: true}`).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from miva_contracts.voice import VoiceContextFrame
from miva_observability import get_logger

from .approvals import ApprovalBackend, ConsoleApprovals
from .confirm import ConfirmGate
from .intake import TicketIntake
from .tools import ConsoleToolbox, RawToolbox

log = get_logger(__name__)
Console = Literal["operator", "sre"]


@dataclass(frozen=True)
class ConsoleProfile:
    console: Console
    agent: str  # MCP endpoint /agents/<agent>/mcp
    prompt: str  # miva_voice/prompts/<prompt>.md (voice)
    chat_prompt: str  # miva_voice/prompts/<chat_prompt>.md (console chat: same tools, text replies)
    voice_confirm: bool = True  # ticket / page need the person's own yes (SRE: the console approval instead)


PROFILES: dict[Console, ConsoleProfile] = {
    "operator": ConsoleProfile("operator", "operator", "operator_console", "operator_chat"),
    "sre": ConsoleProfile("sre", "sre", "sre_console", "sre_chat", voice_confirm=False),  # HITL on the console
}


@dataclass
class ConsoleState:
    session_id: str
    profile: ConsoleProfile
    seat: str  # transport identity of the console seat
    intake: TicketIntake
    gate: ConfirmGate
    toolbox: ConsoleToolbox
    approvals: ConsoleApprovals
    frame: VoiceContextFrame | None = None
    last_seen: float = field(default_factory=time.monotonic)

    @property
    def console(self) -> Console:
        return self.profile.console

    @property
    def prompt(self) -> str:
        return self.profile.prompt


class ConsoleSessions:
    """session id -> ConsoleState. `toolbox_for(agent, scope)` builds the MCP client (composition root decides)."""

    def __init__(
        self,
        toolbox_for: Callable[[str, str], RawToolbox],
        approval_backend: ApprovalBackend,
        *,
        ttl_s: float = 1800.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.toolbox_for, self.ttl_s, self.clock = toolbox_for, ttl_s, clock
        self.approval_backend = approval_backend
        self._states: dict[str, ConsoleState] = {}

    async def get(self, session_id: str, console: Console, seat: str, *, principal=None) -> ConsoleState:
        """`principal`: the signed-in user (from the socket's ticket): approvals are relayed on their behalf."""
        await self._expire()
        st = self._states.get(session_id)
        if st is not None and (st.console != console or st.seat != seat):
            log.info("console or user changed for session: new state", extra={"console": console})
            await st.toolbox.aclose()
            st = None
        if st is None:
            profile = PROFILES[console]
            intake, gate = TicketIntake(), ConfirmGate()
            scope = f"console:{session_id[:24]}"  # what MCP files the calls under (audit + limits)
            box: list[ConsoleToolbox] = []
            approvals = ConsoleApprovals(self.approval_backend, lambda: box[0]._hooks, principal=principal)
            toolbox = ConsoleToolbox(
                self.toolbox_for(profile.agent, scope),
                intake,
                gate,
                None,
                seat=seat,
                approvals=approvals,
                voice_confirm=profile.voice_confirm,
            )
            box.append(toolbox)
            st = ConsoleState(session_id, profile, seat, intake, gate, toolbox, approvals)
            self._states[session_id] = st
            log.info("console state created", extra={"console": console, "sessions": len(self._states)})
        st.last_seen = self.clock()
        return st

    def rekey(self, old: str, new: str) -> None:
        """A new chat got its conversation id: later sockets for that id find the same form and approval cards."""
        st = self._states.pop(old, None)
        if st is not None:
            st.session_id = new
            self._states[new] = st

    async def _expire(self) -> None:
        now = self.clock()
        for sid, st in list(self._states.items()):
            if now - st.last_seen > self.ttl_s:
                del self._states[sid]
                await st.toolbox.aclose()
                log.info("console state expired", extra={"form": st.intake.status})

    async def aclose(self) -> None:
        for st in self._states.values():
            await st.toolbox.aclose()
        self._states.clear()
