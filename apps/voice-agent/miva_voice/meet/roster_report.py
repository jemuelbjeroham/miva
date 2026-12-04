"""Tell the backend who is on the bridge (POST /meetings/roster), so the consoles' live bridges list the people in
the call and keep showing the bridge while the call is on, even after the incident is mitigated.

Sent when the roster (names other than MIVA) or MIVA's conversation state changes, and at least every
`meet.roster_report_s` as a heartbeat; the app sends `ended` when MIVA leaves. Names are Meet display names
(UNTRUSTED): only names go out, never emails. A failed post is logged and never disturbs the call.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Literal, Protocol

from miva_contracts.incident import BridgeRoster
from miva_observability import get_logger

from ..core.bus import Subscription
from ..core.events import RosterSnapshot

log = get_logger(__name__)
MivaState = Literal["listening", "thinking", "speaking"]
STATE: dict[str, MivaState] = {"listening": "listening", "engaged": "thinking", "announcing": "speaking"}


class RosterSink(Protocol):
    async def bridge_roster(self, roster: BridgeRoster) -> bool: ...


def names_of(snap: RosterSnapshot) -> list[str]:
    return sorted({(p.name or "").strip()[:120] for p in snap.participants if not p.is_self and (p.name or "").strip()})


async def report_roster(
    sub: Subscription[RosterSnapshot],
    sink: RosterSink,
    *,
    incident_id: str,
    session_id: str,
    miva_state: Callable[[], str],
    every_s: float = 30.0,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    last: tuple[list[str], str] | None = None
    sent_at = 0.0
    async for snap in sub:
        names, state = names_of(snap)[:100], STATE.get(miva_state(), "listening")
        if (names, state) == last and clock() - sent_at < every_s:
            continue
        try:
            await sink.bridge_roster(BridgeRoster(incident_id=incident_id, session_id=session_id, participants=names,
                                                  miva_state=state))  # fmt: skip
        except Exception as e:  # noqa: BLE001 - the call goes on; the next change or heartbeat tries again
            log.warning("roster not sent", extra={"error": type(e).__name__})
            continue
        if last is None or names != last[0]:
            log.info("bridge roster sent", extra={"participants": len(names)})
        last, sent_at = (names, state), clock()
