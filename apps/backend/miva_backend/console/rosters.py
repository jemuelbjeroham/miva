"""Who is on each bridge right now (POST /meetings/roster from the voice agent), for the consoles' live bridges.

The latest `BridgeRoster` per incident: `MemoryRosters` (tests, one process) or `RedisRosters` (deployed: one hash
next to the incident state, so every backend instance sees the same calls). Ephemeral: not incident history.

`bridge_live()` decides whether a console shows an incident's bridge:
    no ready bridge (or no Meet link)          -> no
    MIVA said the call ended                   -> no
    incident still open                        -> yes (participants when a fresh roster is known)
    incident mitigated / in review             -> only while the call is on (a fresh roster): the call often
                                                  outlives the fault, and people are still in it
    closed                                     -> no
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from miva_contracts import IncidentStatus
from miva_contracts.console import Bridge, BridgeParticipant
from miva_contracts.incident import BridgeRoster, IncidentState

RESOLVED = {IncidentStatus.MITIGATED, IncidentStatus.REVIEW}


class RosterStore(Protocol):
    async def put(self, r: BridgeRoster) -> None: ...
    async def all(self) -> dict[str, BridgeRoster]: ...


class MemoryRosters:
    def __init__(self) -> None:
        self.items: dict[str, BridgeRoster] = {}

    async def put(self, r: BridgeRoster) -> None:
        self.items[r.incident_id] = r

    async def all(self) -> dict[str, BridgeRoster]:
        return dict(self.items)


class RedisRosters:
    def __init__(self, r, prefix: str = "miva") -> None:
        self.r, self.k = r, f"{prefix}:rosters"

    async def put(self, r: BridgeRoster) -> None:
        await self.r.hset(self.k, r.incident_id, r.model_dump_json())

    async def all(self) -> dict[str, BridgeRoster]:
        raw = await self.r.hgetall(self.k)
        out = {}
        for k, v in raw.items():
            r = BridgeRoster.model_validate_json(v)
            out[k if isinstance(k, str) else k.decode()] = r
        return out


def fresh(r: BridgeRoster | None, now: datetime, stale_s: float) -> bool:
    return r is not None and not r.ended and (now - r.ts).total_seconds() <= stale_s


def bridge_live(s: IncidentState, r: BridgeRoster | None, now: datetime, stale_s: float) -> bool:
    b = s.bridge
    if b is None or b.status != "ready" or not b.meet_url or s.status == IncidentStatus.CLOSED:
        return False
    if r is not None and r.ended:
        return False
    if s.status in RESOLVED:
        return fresh(r, now, stale_s)
    return True


def live_bridge(s: IncidentState, r: BridgeRoster | None, severity, now: datetime, stale_s: float) -> Bridge | None:
    """The console's Bridge for an incident, with who is in the call, or None when it is not live."""
    if not bridge_live(s, r, now, stale_s):
        return None
    b = s.bridge
    assert b is not None and b.meet_url
    known = fresh(r, now, stale_s)
    people = [BridgeParticipant(display_name=n) for n in (r.participants if known and r else [])]
    if known and r:
        people.insert(0, BridgeParticipant(display_name="MIVA", is_miva=True))
        state = r.miva_state
    else:
        state = "listening" if b.miva_joined else "away"
    return Bridge(
        incident_id=s.incident_id,
        severity=severity,
        title=b.title or s.summary[:120],
        meet_url=b.meet_url,
        started_at=s.opened_at,
        participants=people,
        miva_state=state,  # type: ignore[arg-type]
    )
