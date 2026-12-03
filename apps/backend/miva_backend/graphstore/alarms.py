"""Alarm episodes and changes in the graph. The correlator is the only writer of Alarm nodes; changes come in over
POST /changes (a change system, a person, the simulator's chaos tools).

Alarm = a correlated EPISODE, never a raw event: repeats of the same detector rule on the same channel / side within
`episode_gap_s` extend one episode (count, last_at). On incident close its episodes are cleared (cleared_at).
    (:Detector)-[:RAISED]->(:Alarm)-[:ON]->(:Channel)   (:Alarm)-[:SHOWS]->(:Symptom)
    (:Alarm)-[:OBSERVED_BY]->(:Probe)   (:Alarm)-[:PART_OF]->(:Incident)   (:Change)-[:ON]->(:Component)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from miva_contracts.incident import Change
from miva_graph.client import GraphClient
from miva_observability import get_logger
from neo4j import AsyncManagedTransaction

log = get_logger(__name__)


@dataclass
class AlarmEpisode:
    id: str
    rule_id: str
    channel: str | None
    side: str | None
    started_at: datetime
    last_at: datetime
    count: int = 1
    incident_id: str | None = None
    symptoms: list[str] = field(default_factory=list)
    probe: str | None = None
    severity_hint: str | None = None
    cleared_at: datetime | None = None


class AlarmRepo(Protocol):
    async def write_episode(self, ep: AlarmEpisode) -> None: ...
    async def clear_incident(self, incident_id: str, at: datetime) -> None: ...
    async def record_change(self, change: Change) -> None: ...
    async def changes_on(self, components: list[str], since: datetime) -> list[Change]: ...


def _overlaps(c: Change, components: list[str], since: datetime) -> bool:
    end = c.until or c.at
    return c.component in components and end >= since


class MemoryAlarmRepo:
    def __init__(self) -> None:
        self.episodes: dict[str, AlarmEpisode] = {}
        self.changes: dict[str, Change] = {}

    async def write_episode(self, ep: AlarmEpisode) -> None:
        self.episodes[ep.id] = ep

    async def clear_incident(self, incident_id: str, at: datetime) -> None:
        for ep in self.episodes.values():
            if ep.incident_id == incident_id and ep.cleared_at is None:
                ep.cleared_at = at

    async def record_change(self, change: Change) -> None:
        self.changes[change.id] = change

    async def changes_on(self, components: list[str], since: datetime) -> list[Change]:
        return sorted((c for c in self.changes.values() if _overlaps(c, components, since)), key=lambda c: c.at)


class Neo4jAlarmRepo:
    def __init__(self, graph: GraphClient) -> None:
        self.g = graph

    async def write_episode(self, ep: AlarmEpisode) -> None:
        async def tx(t: AsyncManagedTransaction) -> None:
            await t.run(
                "MERGE (a:Alarm {id: $id}) SET a.rule_id = $rule, a.started_at = $start, a.last_at = $last, "
                "a.count = $count, a.state = 'active', a.severity_hint = $sev, a.channel = $ch, a.side = $side "
                "MERGE (d:Detector {id: $rule}) MERGE (d)-[:RAISED]->(a) "
                "WITH a FOREACH (c IN $channels | MERGE (x:Channel {id: c}) MERGE (a)-[:ON]->(x)) "
                "FOREACH (s IN $symptoms | MERGE (y:Symptom {id: s}) MERGE (a)-[:SHOWS]->(y)) "
                "FOREACH (p IN $probes | MERGE (z:Probe {id: p}) MERGE (a)-[:OBSERVED_BY]->(z)) "
                "FOREACH (i IN $incidents | MERGE (n:Incident {id: i}) MERGE (a)-[:PART_OF]->(n))",
                id=ep.id, rule=ep.rule_id, start=ep.started_at, last=ep.last_at, count=ep.count,
                sev=ep.severity_hint, ch=ep.channel, side=ep.side, channels=[ep.channel] if ep.channel else [],
                symptoms=ep.symptoms, probes=[ep.probe] if ep.probe else [],
                incidents=[ep.incident_id] if ep.incident_id else [],
            )  # fmt: skip

        await self.g.write(tx)

    async def clear_incident(self, incident_id: str, at: datetime) -> None:
        async def tx(t: AsyncManagedTransaction) -> None:
            await t.run(
                "MATCH (a:Alarm)-[:PART_OF]->(:Incident {id: $id}) WHERE a.cleared_at IS NULL "
                "SET a.cleared_at = $at, a.state = 'cleared'",
                id=incident_id, at=at,
            )  # fmt: skip

        await self.g.write(tx)

    async def record_change(self, change: Change) -> None:
        async def tx(t: AsyncManagedTransaction) -> None:
            await t.run(
                "MERGE (c:Change {id: $id}) SET c.type = $type, c.at = $at, c.until = $until, "
                "c.description = $desc, c.ticket_ref = $ticket, c.component = $comp "
                "MERGE (x:Component {id: $comp}) MERGE (c)-[:ON]->(x)",
                id=change.id, type=change.type, at=change.at, until=change.until, desc=change.description,
                ticket=change.ticket_ref, comp=change.component,
            )  # fmt: skip

        await self.g.write(tx)
        log.info("change recorded", extra={"change_id": change.id, "type": change.type, "component": change.component})

    async def changes_on(self, components: list[str], since: datetime) -> list[Change]:
        rows = await self.g.read(
            "MATCH (c:Change)-[:ON]->(x:Component) WHERE x.id IN $ids AND coalesce(c.until, c.at) >= $since "
            "RETURN c {.id, .type, .at, .until, .description, .ticket_ref, component: x.id} AS c ORDER BY c.at",
            {"ids": components, "since": since},
        )
        out = []
        for r in rows:
            c = {k: (v.to_native() if hasattr(v, "to_native") else v) for k, v in r["c"].items() if v is not None}
            out.append(Change.model_validate(c))
        return out


def episode_window(gap_s: float) -> timedelta:
    return timedelta(seconds=gap_s)
