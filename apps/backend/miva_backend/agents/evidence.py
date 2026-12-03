"""Evidence for the troubleshooting agent, gathered by code before the model is called (no model chooses it):
- recent channel logs from the detector window;
- similar past incidents: the incident's issue searched against the embedded past-incident descriptions (top
  `candidates` chunks), reranked by the cross-encoder, the top `k` incidents kept, each with its work notes and
  resolution gathered from the graph (`rag/retriever.py`, caller "system": MIVA's own workflow sees every level).
Supporting documents are NOT gathered here: the agent asks for them itself (`search_documents`, capped in code).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from miva_contracts import LogEvent
from miva_contracts.incident import IncidentState
from miva_contracts.retrieval import (
    DocumentSearchRequest,
    DocumentSearchResult,
    IncidentSearchRequest,
    RetrievedIncident,
)
from miva_observability import get_logger

from ..ingest.window import EventWindow
from ..rag.retriever import KnowledgeRetriever

log = get_logger(__name__)


def incident_query(st: IncidentState) -> str:
    """What MIVA searches the knowledge with: the issue in words, plus the detector rule and domain when known."""
    det = st.detection
    parts = [st.summary]
    if det is not None:
        desc = det.signal.facts.get("rule_description")
        if desc:
            parts.append(str(desc))
        tags = [x for x in (det.rule_id, det.fault_domain.value if det.fault_domain else None) if x]
        if tags:
            parts.append(f"({', '.join(tags)})")
    return " ".join(parts)[:1000]


@dataclass
class Evidence:
    logs: list[LogEvent] = field(default_factory=list)
    past: list[RetrievedIncident] = field(default_factory=list)
    past_error: str | None = None  # the search failed (the plan goes ahead on logs alone)

    def counts(self) -> dict[str, int]:
        return {"logs": len(self.logs), "past_incidents": len(self.past)}


class EvidenceGatherer:
    def __init__(
        self,
        window: EventWindow,
        retriever: KnowledgeRetriever | None,
        *,
        log_lines: int = 60,
        past_k: int = 5,
        past_candidates: int = 10,
    ) -> None:
        self.window, self.retriever = window, retriever
        self.log_lines, self.past_k, self.past_candidates = log_lines, past_k, past_candidates

    async def gather(self, state: IncidentState) -> Evidence:
        logs = self.window.recent(state.channel, self.log_lines)
        # Most informative first: anything not INFO, then the newest healthy lines for contrast.
        logs = [e for e in logs if e.level != "INFO"][-self.log_lines // 2 :] + [e for e in logs if e.level == "INFO"][
            -self.log_lines // 2 :
        ]
        logs.sort(key=lambda e: e.ts)
        ev = Evidence(logs=logs)
        if self.retriever is not None:
            req = IncidentSearchRequest(
                query=incident_query(state),
                k=self.past_k,
                candidates=max(self.past_candidates, self.past_k),
                exclude=[state.incident_id],
                caller="system",
            )
            try:
                ev.past = (await self.retriever.search_incidents(req)).hits
            except Exception as e:  # noqa: BLE001 - knowledge down: troubleshoot from the logs, say so
                ev.past_error = f"{type(e).__name__}"
                log.warning("past incident search failed", extra={"error": repr(e)[:300]})
        log.info("evidence gathered", extra={**ev.counts(), "past_ids": [p.incident_id for p in ev.past]})
        return ev

    async def search_documents(
        self, query: str, *, with_images: bool = False, doc_types: list[str] | None = None
    ) -> DocumentSearchResult:
        """One document search for MIVA's own workflow (caller "system", approved documents only: MIVA acts on
        them). Raises if retrieval is not set up."""
        if self.retriever is None:
            raise RuntimeError("knowledge retrieval is not configured")
        cfg = self.retriever.cfg
        req = DocumentSearchRequest(
            query=query[:1000], k=cfg.document_k, candidates=cfg.document_candidates, doc_types=doc_types or [],
            include_image_data=with_images, approved_only=True, caller="system",
        )  # fmt: skip
        return await self.retriever.search_documents(req)

    async def document_body(self, document_id: str) -> str:
        return await self.retriever.document_body(document_id, caller="system") if self.retriever else ""
