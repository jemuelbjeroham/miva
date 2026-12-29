"""Backend -> knowledge ingestion service (apps/ingestion): the learning loop sends each closed, reviewed incident
(`POST /learn/incident`: the service decides, in code, known issue -> link, or new issue -> learn).

The ingestion service is a separate component (HTTP only, no import). Best-effort: a failure is logged and shown on
the incident's timeline; the incident is closed either way.
"""

from __future__ import annotations

from typing import Protocol

import httpx
from miva_config import Settings
from miva_contracts.knowledge import IncidentRecord, LearningOutcome
from miva_observability import get_logger

log = get_logger(__name__)


class KnowledgeIngestion(Protocol):
    async def learn_incident(self, record: IncidentRecord) -> LearningOutcome: ...


class KnowledgeIngestClient:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.url = cfg.knowledge.ingestion_url.rstrip("/") + "/learn/incident"
        tok = cfg.meet_bot_token.get_secret_value() if cfg.meet_bot_token else None
        self.headers = {"Authorization": f"Bearer {tok}"} if tok else {}
        self.http = client or httpx.AsyncClient(timeout=cfg.knowledge.request_timeout_s)

    async def learn_incident(self, record: IncidentRecord) -> LearningOutcome:
        r = await self.http.post(self.url, json=record.model_dump(mode="json"), headers=self.headers)
        r.raise_for_status()
        out = LearningOutcome.model_validate(r.json())
        log.info(
            "incident sent to the learning loop",
            extra={"incident_id": record.incident_id, "decision": out.decision, "chunks": out.chunks,
                   "same_as": out.same_as.incident_id if out.same_as else None},
        )  # fmt: skip
        return out

    async def aclose(self) -> None:
        await self.http.aclose()
