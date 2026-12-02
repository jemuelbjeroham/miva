"""An ingestion run: id, counts, final status (both pipelines)."""

from __future__ import annotations

import secrets
from datetime import datetime

from miva_contracts.knowledge import IngestionRun


def new_run(pipeline: str, trigger: str, now: datetime) -> IngestionRun:
    return IngestionRun(
        run_id=f"RUN-{now:%Y%m%dT%H%M%S}-{secrets.token_hex(3)}",
        pipeline=pipeline,  # type: ignore[arg-type]
        trigger=trigger,  # type: ignore[arg-type]
        started_at=now,
    )


def finish_run(run: IngestionRun, now: datetime) -> IngestionRun:
    run.finished_at = now
    run.sources = len(run.results)
    run.ingested = sum(1 for r in run.results if r.status in ("ingested", "dry_run"))
    run.unchanged = sum(1 for r in run.results if r.status == "unchanged")
    run.failed = sum(1 for r in run.results if r.status == "failed")
    totals: dict[str, int] = {}
    for r in run.results:
        for k, n in r.chunks.items():
            totals[k] = totals.get(k, 0) + n
    run.chunks = totals  # type: ignore[assignment]
    run.status = "failed" if run.failed and run.failed == run.sources else ("partial" if run.failed else "done")
    return run
