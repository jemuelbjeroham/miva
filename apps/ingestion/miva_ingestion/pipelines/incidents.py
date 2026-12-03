"""Past incidents pipeline: IncidentRecord -> incident_chunks + the Incident node and its relations.

    record ─▶ unchanged? (content hash) ─▶ skip
           ─▶ short_description, description ─▶ redact ─▶ recursive chunks ─▶ embed ("title: <short> | text: …")
           ─▶ tag each chunk (channels, symptoms, systems, incidents named) + the record's own facts
           ─▶ ONE graph write: Incident {all other details} ─ chunks ─ Channel / Symptom / System / Team / Ticket /
              cited documents
Only the two description fields are embedded; root cause, resolution, plan, severity, team ... live on the Incident
node, and the work notes (ticket comments, redacted) as WorkNote nodes on it: retrieval reaches them through the
chunk's `source_id`. Every chunk carries the incident's `access_level` (record, else knowledge.incident_access_level).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime

from miva_config.config import KnowledgeSettings
from miva_contracts.knowledge import IncidentRecord, IngestionRun, IngestResult
from miva_observability import bind_context, get_logger

from ..chunking import recursive_chunks
from ..embedding import Embedder, document_text
from ..metadata import build, sha
from ..redact import redact
from ..store import Chunk, IncidentWrite, KnowledgeStore
from ..tagging import Mentions, tag, vocabulary
from .runs import finish_run, new_run

log = get_logger(__name__)
FIELDS = ("short_description", "description")


def record_mentions(r: IncidentRecord) -> Mentions:
    """What the record itself says it is about (structured fields, not text)."""
    v = vocabulary()
    m = Mentions(
        channels={r.channel} if r.channel else set(),
        sides={r.side} if r.side else set(),
        symptoms=set(r.symptoms),
        systems=set(r.systems),
    )
    m.domains = {d for s in m.systems if (d := v.domain_of(s))} | ({r.fault_domain} if r.fault_domain else set())
    return m


class IncidentPipeline:
    def __init__(
        self,
        store: KnowledgeStore,
        embedder: Embedder,
        cfg: KnowledgeSettings,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.store, self.embedder, self.cfg, self.clock = store, embedder, cfg, clock

    async def ingest(
        self, records: list[IncidentRecord], *, trigger: str = "cli", force: bool = False, dry_run: bool = False
    ) -> IngestionRun:
        run = new_run("incidents", trigger, self.clock())
        with bind_context(run_id=run.run_id):
            log.info(
                "incident ingestion started", extra={"records": len(records), "trigger": trigger, "dry_run": dry_run}
            )
            for rec in records:
                with bind_context(incident_id=rec.incident_id):
                    run.results.append(await self._one(rec, run.run_id, force=force, dry_run=dry_run))
            finish_run(run, self.clock())
            if not dry_run:
                await self.store.record_run(run)
            log.info(
                "incident ingestion finished",
                extra={"status": run.status, "ingested": run.ingested, "unchanged": run.unchanged, "failed": run.failed,
                       "chunks": run.chunks},
            )  # fmt: skip
        return run

    async def _one(self, r: IncidentRecord, run_id: str, *, force: bool, dry_run: bool) -> IngestResult:
        t0 = time.perf_counter()
        res = IngestResult(run_id=run_id, pipeline="incidents", source_id=r.incident_id, status="ingested")
        try:
            digest = sha(r.model_dump_json())
            access = r.access_level or self.cfg.incident_access_level
            redactions_notes: dict[str, int] = {}
            if not force and not dry_run and await self.store.source_hash("incident", r.incident_id) == digest:
                res.status = "unchanged"
                log.info("incident unchanged: skipped")
                return res
            notes = []
            for n in r.work_notes:
                text, counts = redact(n.text)
                notes.append(n.model_copy(update={"text": text}))
                for k, c in counts.items():
                    redactions_notes[k] = redactions_notes.get(k, 0) + c
            r = r.model_copy(update={"work_notes": notes, "access_level": r.access_level or access})
            own = record_mentions(r)
            pieces: list[tuple[str, str, Mentions]] = []
            redactions: dict[str, int] = dict(redactions_notes)
            for fld in FIELDS:
                text, counts = redact(getattr(r, fld) or "")
                for k, n in counts.items():
                    redactions[k] = redactions.get(k, 0) + n
                for p in recursive_chunks(text, self.cfg.recursive_chunk_chars, self.cfg.recursive_overlap_chars):
                    pieces.append((fld, p, tag(p) | own))
            if redactions:
                res.warnings.append(f"redacted {redactions}")
                log.info("personal data redacted", extra={"counts": redactions})
            title, _ = redact(r.short_description)
            vectors = await self.embedder.embed([document_text(title, p) for _, p, _ in pieces])
            now = self.clock()
            per_field: dict[str, int] = {}
            chunks = []
            for (fld, text, m), vec in zip(pieces, vectors, strict=True):
                i = per_field.get(fld, 0)
                per_field[fld] = i + 1
                meta = build(
                    text=text,
                    chunk_id=f"{r.incident_id}:{fld}:{i}",
                    collection="incident_chunks",
                    source_type="incident",
                    source_id=r.incident_id,
                    parent_id=r.incident_id,
                    index=i,
                    count=sum(1 for f, _, _ in pieces if f == fld),
                    chunker="recursive",
                    field=fld,
                    title=title,
                    mentions=m,
                    ingested_at=now,
                    embedding_model=self.embedder.model,
                    embedding_dim=self.embedder.dim,
                    pipeline_version=self.cfg.pipeline_version,
                    test_fraction=self.cfg.eval_test_fraction,
                    severity=r.severity,
                    owning_team=r.owning_team,
                    ticket_key=r.ticket_key,
                    occurred_at=r.opened_at,
                    access_level=access,
                )
                chunks.append(Chunk(meta=meta, text=text, embedding=vec))
            mentions = own
            for _, _, m in pieces:
                mentions = mentions | m
            res.chunks = {"incident_chunks": len(chunks)}
            res.mentions = mentions.as_dict()
            if dry_run:
                res.status = "dry_run"
            else:
                await self.store.write_incident(
                    IncidentWrite(
                        record=r, sha256=digest, run_id=run_id, ingested_at=now, chunks=chunks, mentions=mentions
                    )
                )
            log.info(
                "incident ingested",
                extra={"chunks": len(chunks), "work_notes": len(r.work_notes), "access_level": access, "ms": _ms(t0),
                       "dry_run": dry_run},
            )  # fmt: skip
        except Exception as e:  # noqa: BLE001 - one bad record must not stop the run
            res.status, res.error = "failed", f"{type(e).__name__}: {e}"[:300]
            log.exception("incident ingestion failed")
        res.ms = _ms(t0)
        return res


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
