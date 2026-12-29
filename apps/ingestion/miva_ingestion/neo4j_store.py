"""Neo4j knowledge store: every write is ONE transaction that replaces the source's previous version.

Incident write:  Incident (all details as properties) ─ chunks (IncidentChunk) ─ WorkNote (NOTE_ON, `seq` order) ─
                 AFFECTS / HAS_SYMPTOM / INVOLVES / ORIGINATED_AT / OWNED_BY / TRACKED_IN / CITES; each chunk MENTIONS
                 what it names.
Document write:  Document ─ DocChunk (NEXT chain) ─ DocImage (raw bytes) ◀ ImageDescription ─ DocTable (rows) ◀
                 TableChunk; every chunk MENTIONS; Document ABOUT_CHANNEL / ABOUT_SYMPTOM / ABOUT_SYSTEM {mentions}.
An Incident or Document named before it is ingested (a citation, an "INC-…" in a manual) is created as a
placeholder and filled in when it arrives, so the relations hold whichever comes first. Labels and relationship
types are fixed strings here (Cypher cannot parameterise them); every value goes in as a parameter.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Any, Literal

from miva_contracts.knowledge import (
    ChunkMetadata,
    ForgetOutcome,
    IngestionRun,
    KnowledgeStats,
    KnownIssue,
    LearnedIncident,
)
from miva_graph.client import GraphClient
from miva_graph.knowledge import BY_NAME, CHUNK_LABEL, COLLECTIONS
from neo4j import AsyncManagedTransaction

from .store import Chunk, DocumentWrite, IncidentWrite, pick_known

log = logging.getLogger(__name__)

META_FIELDS = list(ChunkMetadata.model_fields)

# facet in the metadata -> (entity label, metadata field)
FACETS = (("Channel", "channels"), ("Symptom", "symptoms"), ("System", "systems"), ("Incident", "incident_ids"))


def _chunk_row(c: Chunk) -> dict[str, Any]:
    props = c.meta.model_dump(mode="python")
    props.update(id=c.meta.chunk_id, text=c.text)
    return {"props": {k: v for k, v in props.items() if v is not None}, "embedding": c.embedding}


async def _create_chunks(tx: AsyncManagedTransaction, chunks: list[Chunk], parent_q: str, rel: str) -> None:
    """Create chunk nodes (label from their collection) and link each to its parent (matched by `parent_id`)."""
    by_label: dict[str, list[dict[str, Any]]] = {}
    for c in chunks:
        by_label.setdefault(BY_NAME[c.meta.collection].label, []).append(_chunk_row(c))
    for label, rows in by_label.items():
        await tx.run(
            f"UNWIND $rows AS r MATCH {parent_q} WITH r, p "
            f"CREATE (k:{label}:{CHUNK_LABEL}) SET k = r.props, k.embedding = r.embedding "
            f"CREATE (k)-[:{rel}]->(p)",
            rows=rows,
        )


async def _mentions(tx: AsyncManagedTransaction, chunks: list[Chunk]) -> None:
    for label, fld in FACETS:
        rows = [
            {"chunk": c.meta.chunk_id, "ids": getattr(c.meta, fld)}
            for c in chunks
            if getattr(c.meta, fld) and not (label == "Incident" and c.meta.source_type == "incident")
        ]
        if not rows:
            continue
        extra = " ON CREATE SET e.placeholder = true" if label == "Incident" else ""
        await tx.run(
            f"UNWIND $rows AS r MATCH (k:{CHUNK_LABEL} {{id: r.chunk}}) UNWIND r.ids AS eid "
            f"MERGE (e:{label} {{id: eid}}){extra} MERGE (k)-[:MENTIONS]->(e)",
            rows=rows,
        )


class Neo4jKnowledgeStore:
    def __init__(self, graph: GraphClient, *, embedding_model: str, dim: int) -> None:
        self.g, self.embedding_model, self.dim = graph, embedding_model, dim

    async def ensure_schema(self) -> None:
        await self.g.ensure_schema(self.dim)

    async def source_hash(self, kind: Literal["incident", "document"], source_id: str) -> str | None:
        label = "Incident" if kind == "incident" else "Document"
        rows = await self.g.read(f"MATCH (n:{label} {{id: $id}}) RETURN n.content_sha256 AS h", {"id": source_id})
        return rows[0]["h"] if rows else None

    # ------------------------------------------------------------------ incidents
    async def write_incident(self, w: IncidentWrite) -> None:
        t0 = time.perf_counter()
        r = w.record
        props = r.model_dump(mode="python", exclude={"incident_id", "work_notes"})  # notes: WorkNote nodes
        notes = [
            {"id": f"{r.incident_id}:note:{i}", "seq": i, "at": n.at, "author": n.author, "text": n.text,
             "incident_id": r.incident_id}
            for i, n in enumerate(r.work_notes)
        ]  # fmt: skip
        props.update(
            content_sha256=w.sha256, ingested_at=w.ingested_at, run_id=w.run_id, placeholder=False,
            mentioned_channels=sorted(w.mentions.channels), mentioned_issues=sorted(w.mentions.symptoms),
        )  # fmt: skip
        props = {k: v for k, v in props.items() if v is not None}
        channels = sorted({*([r.channel] if r.channel else []), *w.mentions.channels})
        symptoms = sorted({*r.symptoms, *w.mentions.symptoms})
        systems = sorted({*r.systems, *w.mentions.systems})
        component = (
            f"{r.systems[0]}-{r.channel.lower().replace('-', '')}-{r.side.lower()}"
            if r.channel and r.side and len(r.systems) == 1 and r.systems[0] != "link"
            else None
        )

        async def tx_fn(tx: AsyncManagedTransaction) -> None:
            await tx.run("MERGE (i:Incident {id: $id}) SET i += $props", id=r.incident_id, props=props)
            await tx.run(
                "MATCH (i:Incident {id: $id})<-[:CHUNK_OF|NOTE_ON]-(k:IncidentChunk|WorkNote) DETACH DELETE k",
                id=r.incident_id,
            )
            await tx.run(
                "MATCH (i:Incident {id: $id}) UNWIND $rows AS r CREATE (n:WorkNote) SET n = r "
                "CREATE (n)-[:NOTE_ON]->(i)",
                id=r.incident_id, rows=[{k: v for k, v in n.items() if v is not None} for n in notes],
            )  # fmt: skip
            await tx.run(
                "MATCH (i:Incident {id: $id})"
                "-[x:AFFECTS|HAS_SYMPTOM|INVOLVES|OWNED_BY|TRACKED_IN|CITES|ORIGINATED_AT]->() "
                "WHERE x.recurrence IS NULL DELETE x",  # the learning loop's links to later channels stay
                id=r.incident_id,
            )
            await _create_chunks(tx, w.chunks, "(p:Incident {id: r.props.parent_id})", "CHUNK_OF")
            q = "MATCH (i:Incident {id: $id}) "
            await tx.run(
                q + "UNWIND $v AS x MERGE (e:Channel {id: x}) MERGE (i)-[:AFFECTS]->(e)", id=r.incident_id, v=channels
            )
            await tx.run(
                q + "UNWIND $v AS x MERGE (e:Symptom {id: x}) MERGE (i)-[:HAS_SYMPTOM]->(e)",
                id=r.incident_id,
                v=symptoms,
            )
            await tx.run(
                q + "UNWIND $v AS x MERGE (e:System {id: x}) MERGE (i)-[:INVOLVES]->(e)", id=r.incident_id, v=systems
            )
            await tx.run(
                q + "UNWIND $v AS x MERGE (d:Document {id: x}) ON CREATE SET d.placeholder = true "
                "MERGE (i)-[:CITES]->(d)",
                id=r.incident_id,
                v=r.citations,
            )
            if r.owning_team:
                await tx.run(
                    q + "MERGE (t:Team {id: $t}) MERGE (i)-[:OWNED_BY]->(t)", id=r.incident_id, t=r.owning_team
                )
            if r.ticket_key:
                await tx.run(
                    q + "MERGE (t:Ticket {id: $t}) SET t.system = $s MERGE (i)-[:TRACKED_IN]->(t)",
                    id=r.incident_id, t=r.ticket_key, s=r.ticket_system,
                )  # fmt: skip
            if component:
                await tx.run(
                    q + "MERGE (c:Component {id: $c}) SET c.type = $t MERGE (i)-[:ORIGINATED_AT]->(c)",
                    id=r.incident_id, c=component, t=r.systems[0],
                )  # fmt: skip
            await _mentions(tx, w.chunks)

        await self.g.write(tx_fn)
        log.info(
            "incident written to graph",
            extra={"incident_id": r.incident_id, "chunks": len(w.chunks), "work_notes": len(notes), "ms": _ms(t0)},
        )

    # ------------------------------------------------------------------ documents
    async def write_document(self, w: DocumentWrite) -> None:
        t0 = time.perf_counter()
        props = {
            "title": w.title, "doc_type": w.doc_type, "source_path": w.source_path, "mime": w.mime,
            "content_sha256": w.sha256, "tags": w.tags, "run_id": w.run_id, "ingested_at": w.ingested_at,
            "placeholder": False, "chunks": len(w.chunks), "images": len(w.images), "tables": len(w.tables),
            "access_level": w.access_level,
        }  # fmt: skip
        images = [
            {
                "id": im.id, "data": im.data, "mime": im.mime, "index": im.index, "content_sha256": im.sha256,
                "page": im.page, "section": im.section, "context": im.context[:1000], "width": im.width,
                "height": im.height, "kind": im.kind, "document_id": w.id, "bytes": len(im.data),
                "access_level": w.access_level,
            }
            for im in w.images
        ]  # fmt: skip
        tables = [
            {
                "id": t.id, "index": t.index, "page": t.page, "section": t.section, "context": t.context[:1000],
                "rows_json": json.dumps(t.rows), "markdown": t.markdown, "n_rows": len(t.rows),
                "n_cols": max((len(r) for r in t.rows), default=0), "document_id": w.id,
                "access_level": w.access_level,
            }
            for t in w.tables
        ]  # fmt: skip
        descriptions = [im.description for im in w.images if im.description]
        table_chunks = [c for t in w.tables for c in t.chunks]
        about = {
            label: [{"id": k, "n": n} for k, n in w.mention_counts.get(facet, {}).items()]
            for label, facet in (("Channel", "channels"), ("Symptom", "symptoms"), ("System", "systems"))
        }

        async def tx_fn(tx: AsyncManagedTransaction) -> None:
            await tx.run("MERGE (d:Document {id: $id}) SET d += $props", id=w.id, props=props)
            await tx.run(
                "MATCH (d:Document {id: $id})<-[:IN_DOCUMENT]-(x) OPTIONAL MATCH (x)<-[:DESCRIBES|PART_OF_TABLE]-(y) "
                "DETACH DELETE y, x",
                id=w.id,
            )
            await tx.run("MATCH (d:Document {id: $id})<-[:CHUNK_OF]-(k:DocChunk) DETACH DELETE k", id=w.id)
            await tx.run(
                "MATCH (d:Document {id: $id})-[x:ABOUT_CHANNEL|ABOUT_SYMPTOM|ABOUT_SYSTEM]->() DELETE x", id=w.id
            )
            await _create_chunks(tx, w.chunks, "(p:Document {id: r.props.parent_id})", "CHUNK_OF")
            await tx.run(
                "MATCH (d:Document {id: $id})<-[:CHUNK_OF]-(k:DocChunk) WITH k ORDER BY k.chunk_index "
                "WITH collect(k) AS ks UNWIND range(0, size(ks) - 2) AS i "
                "WITH ks[i] AS a, ks[i + 1] AS b CREATE (a)-[:NEXT]->(b)",
                id=w.id,
            )
            await tx.run(
                "MATCH (d:Document {id: $id}) UNWIND $rows AS r "
                "CREATE (x:DocImage) SET x = r CREATE (x)-[:IN_DOCUMENT]->(d)",
                id=w.id, rows=[{k: v for k, v in i.items() if v is not None} for i in images],
            )  # fmt: skip
            await tx.run(
                "MATCH (d:Document {id: $id}) UNWIND $rows AS r "
                "CREATE (x:DocTable) SET x = r CREATE (x)-[:IN_DOCUMENT]->(d)",
                id=w.id, rows=[{k: v for k, v in t.items() if v is not None} for t in tables],
            )  # fmt: skip
            await _create_chunks(tx, descriptions, "(p:DocImage {id: r.props.parent_id})", "DESCRIBES")
            await _create_chunks(tx, table_chunks, "(p:DocTable {id: r.props.parent_id})", "PART_OF_TABLE")
            for label, rel in (("Channel", "ABOUT_CHANNEL"), ("Symptom", "ABOUT_SYMPTOM"), ("System", "ABOUT_SYSTEM")):
                await tx.run(
                    f"MATCH (d:Document {{id: $id}}) UNWIND $rows AS r MERGE (e:{label} {{id: r.id}}) "
                    f"MERGE (d)-[x:{rel}]->(e) SET x.mentions = r.n",
                    id=w.id, rows=about[label],
                )  # fmt: skip
            await _mentions(tx, [*w.chunks, *descriptions, *table_chunks])

        await self.g.write(tx_fn)
        log.info(
            "document written to graph",
            extra={
                "doc_id": w.id,
                "chunks": len(w.chunks),
                "images": len(images),
                "tables": len(tables),
                "ms": _ms(t0),
            },
        )

    # ------------------------------------------------------------------ the learning loop
    async def same_issue(
        self, systems: list[str], symptoms: list[str], rule_id: str | None, *, exclude: str
    ) -> KnownIssue | None:
        if not systems:
            return None
        rows = await self.g.read(
            "MATCH (i:Incident) WHERE i.content_sha256 IS NOT NULL AND i.id <> $ex AND $sys IN coalesce(i.systems, []) "
            "RETURN i.id AS id, i.short_description AS sd, i.systems AS systems, i.symptoms AS symptoms, "
            "i.rule_id AS rule, i.ticket_key AS ticket, i.resolution AS resolution, "
            "coalesce(i.occurrences, 1) AS occ, [(i)-[:AFFECTS]->(c:Channel) | c.id] AS channels",
            {"ex": exclude, "sys": systems[0]},
        )
        cands = [
            KnownIssue(
                incident_id=r["id"],
                short_description=r["sd"] or r["id"],
                channels=sorted(set(r["channels"] or [])),
                ticket_key=r["ticket"],
                rule_id=r["rule"],
                systems=list(r["systems"] or []),
                symptoms=list(r["symptoms"] or []),
                resolution=r["resolution"],
                occurrences=int(r["occ"]),
            )  # fmt: skip
            for r in rows
        ]
        return pick_known(cands, systems, symptoms, rule_id)

    async def link_recurrence(
        self, known_id: str, incident_id: str, channel: str | None, ticket_key: str | None, at: datetime
    ) -> None:
        """The same issue again (another channel, or the same one): the learned incident now AFFECTS that channel
        too, and the new incident is a RECURRENCE_OF it. Nothing is re-embedded."""

        async def tx_fn(tx: AsyncManagedTransaction) -> None:
            seen = await (
                await tx.run(
                    "MATCH (k:Incident {id: $k}) MERGE (n:Incident {id: $n}) "
                    "WITH k, n, EXISTS { (n)-[:RECURRENCE_OF]->(k) } AS seen "
                    "SET n.recurrence_of = $k MERGE (n)-[:RECURRENCE_OF]->(k) "
                    "SET k.occurrences = coalesce(k.occurrences, 1) + CASE WHEN seen THEN 0 ELSE 1 END "
                    "RETURN seen",
                    k=known_id,
                    n=incident_id,
                )  # fmt: skip
            ).single()
            if channel:
                await tx.run(
                    "MATCH (k:Incident {id: $k}) MERGE (c:Channel {id: $ch}) MERGE (k)-[a:AFFECTS]->(c) "
                    "ON CREATE SET a.recurrence = true "
                    "SET a.incidents = CASE WHEN $n IN coalesce(a.incidents, []) THEN a.incidents "
                    "ELSE coalesce(a.incidents, []) + $n END, a.last_seen = $at",
                    k=known_id, ch=channel, n=incident_id, at=at,
                )  # fmt: skip
            if ticket_key:
                await tx.run(
                    "MATCH (n:Incident {id: $n}) MERGE (t:Ticket {id: $t}) MERGE (n)-[:TRACKED_IN]->(t)",
                    n=incident_id, t=ticket_key,
                )  # fmt: skip
            log.info("recurrence linked", extra={"known": known_id, "incident_id": incident_id, "channel": channel,
                                                 "again": bool(seen and seen["seen"])})  # fmt: skip

        await self.g.write(tx_fn)

    async def learned_incidents(self) -> list[LearnedIncident]:
        rows = await self.g.read(
            "MATCH (i:Incident) WHERE i.content_sha256 IS NOT NULL "
            "RETURN i.id AS id, i.short_description AS sd, i.source AS source, i.systems AS systems, "
            "i.ingested_at AS at, [(i)-[:AFFECTS]->(c:Channel) | c.id] AS channels, "
            "COUNT { (i)<-[:CHUNK_OF]-() } AS chunks, [(r:Incident)-[:RECURRENCE_OF]->(i) | r.id] AS recs "
            "ORDER BY i.id"
        )
        return [
            LearnedIncident(
                incident_id=r["id"],
                short_description=r["sd"] or r["id"],
                source=r["source"],
                channels=sorted(set(r["channels"] or [])),
                systems=list(r["systems"] or []),
                chunks=int(r["chunks"]),
                recurrences=sorted(r["recs"] or []),
                ingested_at=r["at"].to_native() if hasattr(r["at"], "to_native") else r["at"],
            )  # fmt: skip
            for r in rows
        ]

    async def forget_incident(self, incident_id: str) -> ForgetOutcome:
        """Remove what MIVA learned from an incident: its chunks (the vectors), work notes, knowledge relations and
        the recurrences tied to it. The Incident node stays (the incident archive's history), unmarked as knowledge,
        so retrieval and the learning loop no longer see it."""
        out: dict[str, Any] = {}

        async def tx_fn(tx: AsyncManagedTransaction) -> None:
            row = await (
                await tx.run(
                    "MATCH (i:Incident {id: $id}) "
                    "OPTIONAL MATCH (i)<-[:CHUNK_OF]-(k) WITH i, collect(k) AS ks "
                    "OPTIONAL MATCH (i)<-[:NOTE_ON]-(n:WorkNote) WITH i, ks, collect(n) AS ns "
                    "OPTIONAL MATCH (r:Incident)-[:RECURRENCE_OF]->(i) WITH i, ks, ns, collect(r) AS rs "
                    "RETURN size(ks) AS chunks, size(ns) AS notes, [r IN rs | r.id] AS recs, "
                    "i.content_sha256 IS NOT NULL OR i.recurrence_of IS NOT NULL AS known",
                    id=incident_id,
                )  # fmt: skip
            ).single()
            if row is None:
                out.update(forgotten=False)
                return
            await tx.run("MATCH (i:Incident {id: $id})<-[:CHUNK_OF|NOTE_ON]-(k) DETACH DELETE k", id=incident_id)
            await tx.run(
                "MATCH (i:Incident {id: $id})"
                "-[x:AFFECTS|HAS_SYMPTOM|INVOLVES|OWNED_BY|TRACKED_IN|CITES|ORIGINATED_AT|RECURRENCE_OF]->() DELETE x",
                id=incident_id,
            )
            await tx.run(
                "MATCH (r:Incident)-[x:RECURRENCE_OF]->(:Incident {id: $id}) DELETE x REMOVE r.recurrence_of",
                id=incident_id,
            )
            await tx.run(  # it was itself a recurrence: drop it from the learned incident's channel links
                "MATCH (:Incident)-[a:AFFECTS]->(:Channel) WHERE $id IN coalesce(a.incidents, []) "
                "SET a.incidents = [x IN a.incidents WHERE x <> $id] "
                "WITH a WHERE a.recurrence AND size(a.incidents) = 0 DELETE a",
                id=incident_id,
            )
            await tx.run(
                "MATCH (i:Incident {id: $id}) REMOVE i.content_sha256, i.recurrence_of, i.occurrences, i.source "
                "SET i.forgotten_at = datetime()",
                id=incident_id,
            )
            out.update(forgotten=bool(row["known"]), chunks=row["chunks"], work_notes=row["notes"],
                       unlinked=sorted(row["recs"] or []))  # fmt: skip

        await self.g.write(tx_fn)
        res = ForgetOutcome(incident_id=incident_id, **out)
        log.info("incident forgotten", extra={"incident_id": incident_id, "chunks": res.chunks,
                                              "unlinked": res.unlinked, "forgotten": res.forgotten})  # fmt: skip
        return res

    # ------------------------------------------------------------------ runs, stats, labels
    async def record_run(self, run: IngestionRun) -> None:
        props = run.model_dump(mode="python", exclude={"results", "run_id", "chunks"})
        props["chunks_json"] = json.dumps(run.chunks)

        async def tx_fn(tx: AsyncManagedTransaction) -> None:
            await tx.run(
                "MERGE (r:IngestionRun {id: $id}) SET r += $props",
                id=run.run_id, props={k: v for k, v in props.items() if v is not None},
            )  # fmt: skip
            for label, pipeline in (("Incident", "incidents"), ("Document", "documents")):
                if run.pipeline != pipeline:
                    continue
                ids = [x.source_id for x in run.results if x.status == "ingested"]
                await tx.run(
                    f"MATCH (r:IngestionRun {{id: $id}}) UNWIND $ids AS sid MATCH (n:{label} {{id: sid}}) "
                    "MERGE (r)-[:INGESTED]->(n)",
                    id=run.run_id, ids=ids,
                )  # fmt: skip

        await self.g.write(tx_fn)

    async def stats(self) -> KnowledgeStats:
        cols = {c.name: (await self.g.read(f"MATCH (n:{c.label}) RETURN count(n) AS n"))[0]["n"] for c in COLLECTIONS}
        nodes = {}
        for label in ("Incident", "WorkNote", "Document", "DocImage", "DocTable", "Channel", "Symptom", "System",
                      "IngestionRun"):  # fmt: skip
            nodes[label] = (await self.g.read(f"MATCH (n:{label}) RETURN count(n) AS n"))[0]["n"]
        rels = (await self.g.read("MATCH ()-[r]->() RETURN count(r) AS n"))[0]["n"]
        return KnowledgeStats(
            collections=cols,  # type: ignore[arg-type]
            nodes=nodes,
            relationships=rels,
            embedding_model=self.embedding_model,
            embedding_dim=self.dim,
        )

    async def chunk_metadata(self) -> list[ChunkMetadata]:
        proj = ", ".join(f".{f}" for f in META_FIELDS)
        rows = await self.g.read(f"MATCH (k:{CHUNK_LABEL}) RETURN k {{{proj}}} AS m ORDER BY k.id")
        out = []
        for r in rows:
            m = {k: (v.to_native() if hasattr(v, "to_native") else v) for k, v in r["m"].items() if v is not None}
            out.append(ChunkMetadata.model_validate(m))
        return out

    async def aclose(self) -> None:
        await self.g.__aexit__(None, None, None)


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
