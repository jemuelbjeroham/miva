"""Auto-answer: whether MIVA answers the owner's incoming calls. A switch the owner flips at run time (the SRE console's
phone controls, or a console agent's set_auto_answer through the MCP server); phone_audio.auto_answer is only its
default until someone flips it. Kept in Redis (`<prefix>:phone:auto_answer`, no expiry) so a restart keeps it.

Off: the incoming desk leaves the call ringing for the owner to pick up on the handset (or not). Deciding is code.
"""

from __future__ import annotations

import logging

from miva_contracts.call_audio import AutoAnswerChange, AutoAnswerState

from .session import now
from .store import CallStore

log = logging.getLogger(__name__)


class AutoAnswerSwitch:
    def __init__(self, store: CallStore, default: bool) -> None:
        self.store, self.default = store, default
        self._last: AutoAnswerState | None = None  # used when the store is unreachable

    async def state(self) -> AutoAnswerState:
        try:
            stored = await self.store.get_auto_answer()
        except Exception as e:  # noqa: BLE001 - Redis down: the last known state (else the default) decides
            log.warning("auto-answer state unavailable: using the last known", extra={"error": type(e).__name__})
            stored = self._last
        self._last = stored or self._last
        return stored or AutoAnswerState(enabled=self.default)

    async def enabled(self) -> bool:
        return (await self.state()).enabled

    async def set(self, change: AutoAnswerChange) -> AutoAnswerState:
        st = AutoAnswerState(enabled=change.enabled, by=change.by, at=now())
        await self.store.set_auto_answer(st)
        self._last = st
        log.info("auto-answer switched", extra={"enabled": st.enabled, "by": st.by})
        return st
