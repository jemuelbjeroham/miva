"""Redis incident state (fast shared access for every agent, the voice agent's context, and the consoles).

Layout (prefix `miva`):
    miva:inc:{id}              hash   meta, status, version, updated_at, one JSON field per section, agent:{name}
    miva:inc:{id}:timeline     stream append-only timeline (capped at timeline_max)
    miva:open:{rule}:{channel} string open incident for merging repeat signals (TTL)
    miva:incidents             zset   incident ids by open time
    miva:changes               pubsub StateChange JSON on every write
Each write is one MULTI/EXEC (field + version bump + updated_at), then a PUBLISH.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import datetime

import redis.asyncio as aioredis
from miva_contracts import Incident, IncidentStatus, Signal, TimelineEntry
from miva_contracts.incident import (
    SECTION_MODELS,
    AgentRun,
    DetectionSection,
    IncidentState,
    StateChange,
)
from miva_observability import get_logger
from pydantic import BaseModel

from .store import UnknownIncident, check_writer, now

log = get_logger(__name__)


class RedisStateStore:
    def __init__(
        self,
        client: aioredis.Redis,
        *,
        prefix: str = "miva",
        open_ttl_s: int = 21600,
        timeline_max: int = 500,
        correlate_s: float = 600.0,
    ):
        self.r, self.p, self.open_ttl_s, self.timeline_max = client, prefix, open_ttl_s, timeline_max
        self.correlate_s = correlate_s

    @classmethod
    def from_url(cls, url: str, **kw) -> RedisStateStore:
        return cls(aioredis.from_url(url, decode_responses=True), **kw)

    def _k(self, incident_id: str) -> str:
        return f"{self.p}:inc:{incident_id}"

    def _open_key(self, rule_id: str, channel: str | None) -> str:
        return f"{self.p}:open:{rule_id}:{channel or '_global'}"

    async def _publish(self, incident_id: str, version: int, section: str) -> None:
        change = StateChange(incident_id=incident_id, version=version, section=section)
        await self.r.publish(f"{self.p}:changes", change.model_dump_json())

    async def open_incident(self, signal: Signal, detection: DetectionSection) -> IncidentState:
        inc_id = Incident(summary=signal.summary).id
        t = now()
        meta = {"incident_id": inc_id, "opened_at": t.isoformat(), "channel": signal.channel, "summary": signal.summary}
        async with self.r.pipeline(transaction=True) as pipe:
            pipe.hset(
                self._k(inc_id),
                mapping={
                    "meta": json.dumps(meta),
                    "status": IncidentStatus.DETECTED.value,
                    "version": 1,
                    "updated_at": t.isoformat(),
                    "detection": detection.model_dump_json(),
                },
            )
            pipe.xadd(
                f"{self._k(inc_id)}:timeline",
                {"actor": "detector", "event": f"signal {signal.detector}", "ts": t.isoformat()},
                maxlen=self.timeline_max,
                approximate=True,
            )
            pipe.zadd(f"{self.p}:incidents", {inc_id: t.timestamp()})
            pipe.set(self._open_key(detection.rule_id, signal.channel), inc_id, ex=self.open_ttl_s)
            if signal.channel:
                pipe.set(f"{self.p}:open-channel:{signal.channel}", inc_id, ex=max(1, int(self.correlate_s)))
            await pipe.execute()
        await self._publish(inc_id, 1, "opened")
        log.info("incident opened (redis)", extra={"incident_id": inc_id, "rule": detection.rule_id})
        st = await self.get(inc_id)
        assert st is not None
        return st

    async def find_open(self, rule_id: str, channel: str | None) -> str | None:
        inc = await self.r.get(self._open_key(rule_id, channel))
        if not inc:
            return None
        status = await self.r.hget(self._k(inc), "status")
        return inc if status and status != IncidentStatus.CLOSED.value else None

    async def find_open_on_channel(self, channel: str) -> str | None:
        inc = await self.r.get(f"{self.p}:open-channel:{channel}")
        if not inc:
            return None
        status = await self.r.hget(self._k(inc), "status")
        return inc if status and status != IncidentStatus.CLOSED.value else None

    async def _write(self, incident_id: str, section: str, fields: dict[str, str]) -> int:
        key = self._k(incident_id)
        if not await self.r.exists(key):
            raise UnknownIncident(incident_id)
        async with self.r.pipeline(transaction=True) as pipe:
            if fields:
                pipe.hset(key, mapping=fields)
            pipe.hincrby(key, "version", 1)
            pipe.hset(key, "updated_at", now().isoformat())
            res = await pipe.execute()
        version = int(res[1] if fields else res[0])
        await self._publish(incident_id, version, section)
        log.debug("state written", extra={"incident_id": incident_id, "section": section, "version": version})
        return version

    async def put_section(self, incident_id: str, section: str, value: BaseModel, *, writer: str) -> int:
        check_writer(section, value, writer)
        return await self._write(incident_id, section, {section: value.model_dump_json()})

    async def set_agent(self, incident_id: str, agent: str, run: AgentRun) -> int:
        return await self._write(incident_id, "agents", {f"agent:{agent}": run.model_dump_json()})

    async def set_status(self, incident_id: str, status: IncidentStatus) -> int:
        return await self._write(incident_id, "status", {"status": status.value})

    async def add_timeline(self, incident_id: str, actor: str, event: str) -> int:
        if not await self.r.exists(self._k(incident_id)):
            raise UnknownIncident(incident_id)
        await self.r.xadd(
            f"{self._k(incident_id)}:timeline",
            {"actor": actor, "event": event[:500], "ts": now().isoformat()},
            maxlen=self.timeline_max,
            approximate=True,
        )
        return await self._write(incident_id, "timeline", {})

    async def get(self, incident_id: str) -> IncidentState | None:
        h = await self.r.hgetall(self._k(incident_id))
        if not h:
            return None
        meta = json.loads(h["meta"])
        entries = await self.r.xrevrange(f"{self._k(incident_id)}:timeline", count=self.timeline_max)
        timeline = [
            TimelineEntry(ts=datetime.fromisoformat(f["ts"]), actor=f["actor"], event=f["event"])
            for _id, f in reversed(entries)
        ]
        sections = {s: m.model_validate_json(h[s]) for s, m in SECTION_MODELS.items() if s in h}
        agents = {k[6:]: AgentRun.model_validate_json(v) for k, v in h.items() if k.startswith("agent:")}
        return IncidentState(
            incident_id=meta["incident_id"],
            version=int(h["version"]),
            opened_at=datetime.fromisoformat(meta["opened_at"]),
            updated_at=datetime.fromisoformat(h["updated_at"]),
            status=IncidentStatus(h["status"]),
            channel=meta.get("channel"),
            summary=meta["summary"],
            agents=agents,
            timeline=timeline,
            **sections,
        )

    async def restore(self, st: IncidentState) -> None:
        """Put an incident back from its durable record (the graph) after Redis lost it. Same layout as a live one."""
        meta = {"incident_id": st.incident_id, "opened_at": st.opened_at.isoformat(), "channel": st.channel,
                "summary": st.summary}  # fmt: skip
        fields = {"meta": json.dumps(meta), "status": st.status.value, "version": st.version,
                  "updated_at": st.updated_at.isoformat()}  # fmt: skip
        fields |= {s: getattr(st, s).model_dump_json() for s in SECTION_MODELS if getattr(st, s) is not None}
        fields |= {f"agent:{k}": r.model_dump_json() for k, r in st.agents.items()}
        key = self._k(st.incident_id)
        async with self.r.pipeline(transaction=True) as pipe:
            pipe.delete(key, f"{key}:timeline")
            pipe.hset(key, mapping=fields)
            for e in st.timeline[-self.timeline_max :]:
                pipe.xadd(f"{key}:timeline", {"actor": e.actor, "event": e.event[:500], "ts": e.ts.isoformat()})
            pipe.zadd(f"{self.p}:incidents", {st.incident_id: st.opened_at.timestamp()})
            if st.detection and st.status != IncidentStatus.CLOSED:
                pipe.set(self._open_key(st.detection.rule_id, st.channel), st.incident_id, ex=self.open_ttl_s)
            await pipe.execute()
        log.info("incident restored (redis)", extra={"incident_id": st.incident_id, "version": st.version})

    async def list_recent(self, limit: int = 50) -> list[IncidentState]:
        ids = await self.r.zrevrange(f"{self.p}:incidents", 0, limit - 1)
        out = [await self.get(i) for i in ids]
        return [s for s in out if s is not None]

    async def changes(self) -> AsyncIterator[StateChange]:
        pubsub = self.r.pubsub()
        await pubsub.subscribe(f"{self.p}:changes")
        log.info("following incident changes (redis pub/sub)")
        try:
            async for msg in pubsub.listen():
                if msg.get("type") == "message":
                    yield StateChange.model_validate_json(msg["data"])
        finally:
            await pubsub.unsubscribe()
            await pubsub.aclose()

    async def close(self) -> None:
        await self.r.aclose()
