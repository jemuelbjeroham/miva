"""Backend -> knowledge ingestion service (apps/ingestion): the learning loop sends each closed, reviewed incident.

The ingestion service is a separate component (HTTP only, no import). Best-effort: a failure is logged and shown on
the incident's timeline; the incident is closed either way.
"""

from __future__ import annotations

from typing import Protocol

import httpx
from miva_config import Settings
from miva_contracts.knowledge import IncidentRecord, IngestionRun
from miva_observability import get_logger

log = get_logger(__name__)


class KnowledgeIngestion(Protocol):
    async def ingest_incident(self, record: IncidentRecord) -> IngestionRun: ...


class KnowledgeIngestClient:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.url = cfg.knowledge.ingestion_url.rstrip("/") + "/ingest/incidents"
        tok = cfg.meet_bot_token.get_secret_value() if cfg.meet_bot_token else None
        self.headers = {"Authorization": f"Bearer {tok}"} if tok else {}
        self.http = client or httpx.AsyncClient(timeout=cfg.knowledge.request_timeout_s)

    async def ingest_incident(self, record: IncidentRecord) -> IngestionRun:
        r = await self.http.post(
            self.url,
            params={"trigger": "learning_loop"},
            json=[record.model_dump(mode="json")],
            headers=self.headers,
        )
        r.raise_for_status()
        run = IngestionRun.model_validate(r.json())
        log.info(
            "incident sent to knowledge ingestion",
            extra={"incident_id": record.incident_id, "run_id": run.run_id, "status": run.status, "chunks": run.chunks},
        )
        return run

    async def aclose(self) -> None:
        await self.http.aclose()
