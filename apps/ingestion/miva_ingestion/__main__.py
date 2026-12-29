"""Ingestion CLI (each pipeline runs on its own, without the service).

    python -m miva_ingestion incidents --file seed/past_tickets.jsonl [--force] [--dry-run]
    python -m miva_ingestion documents PATH [PATH ...] [--doc-type runbook] [--tag t] [--force] [--dry-run]
    python -m miva_ingestion schema                      # constraints + the four vector indexes (idempotent)
    python -m miva_ingestion stats                       # chunks per collection, nodes, relationships
    python -m miva_ingestion export-labels --out FILE    # chunk id, collection, source, labels, split (eval qrels)
    python -m miva_ingestion learned [--system encoder]  # the incidents MIVA has learned (and their recurrences)
    python -m miva_ingestion forget INC-… [INC-…]        # forget what MIVA learned from them (history stays)
--dry-run: no Neo4j, no Gemini (hash embeddings, captions as text): shows what would be stored.
Make targets: make ingest-incidents · make ingest-docs · make knowledge-stats
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from miva_config import settings
from miva_contracts.knowledge import ACCESS_LEVELS, IncidentRecord, IngestionRun
from miva_observability import Observability

from .application import IngestionApp


def _print_run(run: IngestionRun) -> None:
    print(f"{run.run_id}  {run.pipeline}  {run.status}: {run.ingested} ingested, {run.unchanged} unchanged, "
          f"{run.failed} failed  chunks={dict(run.chunks)}")  # fmt: skip
    for r in run.results:
        extra = f"  images={r.images} tables={r.tables}" if run.pipeline == "documents" else ""
        mentions = ", ".join(f"{k}={v}" for k, v in r.mentions.items() if v)
        print(f"  {r.status:<9} {r.source_id:<32} {dict(r.chunks)}{extra}  {r.ms} ms")
        if mentions:
            print(f"            about: {mentions}")
        for w in r.warnings:
            print(f"            warning: {w}")
        if r.error:
            print(f"            error: {r.error}")


def _records(path: Path) -> list[IncidentRecord]:
    out = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if line.strip() and not line.lstrip().startswith("//"):
            try:
                out.append(IncidentRecord.model_validate_json(line))
            except ValueError as e:
                raise SystemExit(f"{path}:{n}: not a valid incident record: {e}") from None
    return out


async def _main(a: argparse.Namespace) -> int:
    cfg = settings()
    async with Observability("ingestion", cfg), IngestionApp(cfg, dry_run=getattr(a, "dry_run", False)) as app:
        if a.cmd == "incidents":
            run = await app.incidents.ingest(_records(Path(a.file)), trigger="cli", force=a.force, dry_run=a.dry_run)
            _print_run(run)
            return 0 if run.status != "failed" else 1
        if a.cmd == "documents":
            run = await app.documents.ingest(
                [Path(p) for p in a.paths], doc_type=a.doc_type, tags=a.tag, access_level=a.access_level,
                trigger="cli", force=a.force, dry_run=a.dry_run,
            )  # fmt: skip
            _print_run(run)
            return 0 if run.status != "failed" else 1
        if a.cmd == "schema":
            print("schema ensured (constraints, 4 vector indexes, full-text index)")
            return 0
        if a.cmd == "stats":
            print(json.dumps((await app.store.stats()).model_dump(), indent=2))
            return 0
        if a.cmd == "learned":
            rows = [x for x in await app.store.learned_incidents() if not a.system or a.system in x.systems]
            for x in rows:
                again = f"  same issue again: {', '.join(x.recurrences)}" if x.recurrences else ""
                where = ",".join(x.channels)
                print(f"{x.incident_id:<14} {(x.source or '-'):<13} {','.join(x.systems):<12} "
                      f"{where:<14} {x.chunks:>2} chunks  {x.short_description[:60]}{again}")  # fmt: skip
            print(f"{len(rows)} learned incident(s)")
            return 0
        if a.cmd == "forget":
            for iid in a.ids:
                out = await app.store.forget_incident(iid)
                if out.forgotten:
                    print(f"forgot {iid}: {out.chunks} chunks, {out.work_notes} work notes"
                          + (f"; unlinked {', '.join(out.unlinked)}" if out.unlinked else ""))  # fmt: skip
                else:
                    print(f"{iid}: nothing learned to forget")
            return 0
        if a.cmd == "export-labels":
            metas = await app.store.chunk_metadata()
            keep = ("chunk_id", "collection", "source_type", "source_id", "parent_id", "labels", "eval_split")
            lines = [json.dumps({k: getattr(m, k) for k in keep}) for m in metas]
            await asyncio.to_thread(Path(a.out).write_text, "\n".join(lines) + "\n")
            print(f"{len(metas)} chunks -> {a.out}")
            return 0
    return 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="miva_ingestion", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("incidents", help="ingest past incidents / tickets (JSON lines of IncidentRecord)")
    p.add_argument("--file", required=True)
    p.add_argument("--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("documents", help="ingest documents (.md .txt .pdf .docx, or folders of them)")
    p.add_argument("paths", nargs="+")
    p.add_argument("--doc-type", default=None)
    p.add_argument("--tag", action="append", default=[])
    p.add_argument("--access-level", default=None, choices=list(ACCESS_LEVELS), help="overrides the front matter")
    p.add_argument("--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    sub.add_parser("schema")
    sub.add_parser("stats")
    p = sub.add_parser("learned", help="the incidents MIVA has learned")
    p.add_argument("--system", default=None, help="only those about this system (encoder, playout, ...)")
    p = sub.add_parser("forget", help="forget what MIVA learned from incidents (their history stays)")
    p.add_argument("ids", nargs="+")
    p = sub.add_parser("export-labels")
    p.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        return asyncio.run(_main(a))
    except Exception as e:  # noqa: BLE001 - a clear line for the person at the terminal
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
