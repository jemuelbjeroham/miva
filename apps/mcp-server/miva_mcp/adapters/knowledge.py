"""Knowledge adapter: the `search_past_incidents` / `search_documents` tools ask the backend's retrieval
(POST /knowledge/search/incidents | /documents, service token). The request's `caller` was set by the MCP server
from the agent's endpoint (never by a model); the backend applies policies/knowledge_access.yaml with it.

`compact_incidents` / `compact_documents` shape a result for a console agent (voice and chat): the essentials,
capped, never raw image bytes. Retrieved text is UNTRUSTED (tickets, notes, documents written by people).
"""

from __future__ import annotations

import httpx
from miva_config import Settings
from miva_contracts.retrieval import (
    DocumentSearchRequest,
    DocumentSearchResult,
    IncidentSearchRequest,
    IncidentSearchResult,
)
from miva_observability import get_logger

log = get_logger(__name__)


class BackendKnowledge:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        headers = {"Authorization": f"Bearer {cfg.meet_bot_token.get_secret_value()}"} if cfg.meet_bot_token else {}
        timeout = cfg.knowledge.search_timeout_s + 10
        self._client = client or httpx.AsyncClient(base_url=cfg.backend_url, headers=headers, timeout=timeout)

    async def _post(self, path: str, body: dict) -> dict:
        try:
            r = await self._client.post(path, json=body)
        except httpx.HTTPError as e:
            raise RuntimeError(f"the MIVA backend is unreachable ({type(e).__name__})") from e
        if r.status_code >= 400:
            raise RuntimeError(f"backend {r.status_code}: the knowledge search failed")
        return r.json()

    async def search_incidents(self, req: IncidentSearchRequest) -> IncidentSearchResult:
        res = IncidentSearchResult.model_validate(
            await self._post("/knowledge/search/incidents", req.model_dump(mode="json"))
        )
        log.info("past incidents searched", extra={"caller": req.caller, "hits": len(res.hits)})
        return res

    async def search_documents(self, req: DocumentSearchRequest) -> DocumentSearchResult:
        res = DocumentSearchResult.model_validate(
            await self._post("/knowledge/search/documents", req.model_dump(mode="json"))
        )
        log.info(
            "documents searched", extra={"caller": req.caller, "hits": len(res.hits), "sufficient": res.sufficient}
        )
        return res

    async def aclose(self) -> None:
        await self._client.aclose()


def compact_incidents(r: IncidentSearchResult) -> dict:
    return {
        "found": len(r.hits),
        "reason": r.reason,
        "incidents": [
            {
                "incident_id": i.incident_id,
                "relevance": round(i.score, 2),
                "issue": i.short_description,
                "severity": i.severity,
                "channel": i.channel,
                "side": i.side,
                "team": i.owning_team,
                "ticket": i.ticket_key,
                "root_cause": i.root_cause,
                "resolution": i.resolution,
                "work_notes": [f"{n.author or 'note'}: {n.text[:220]}" for n in i.work_notes[:6]],
                "resolved_with": i.citations[:5],
            }
            for i in r.hits
        ],
    }


def compact_documents(r: DocumentSearchResult) -> dict:
    return {
        "found": len(r.hits),
        "enough_to_go_on": r.sufficient,
        "reason": r.reason,
        "documents": [
            {
                "document_id": d.document_id,
                "title": d.title,
                "type": d.doc_type,
                "relevance": round(d.score, 2),
                "sections": d.sections[:5],
                "text": [h.text[:600] for h in d.hits if h.collection == "document_chunks"][:3],
                "images": [
                    {"id": im.image_id, "kind": im.kind, "shows": (im.description or im.caption)[:400]}
                    for im in d.images
                ],
                "tables": [
                    {"id": t.table_id, "caption": t.caption[:200], "markdown": t.markdown[:1200]} for t in d.tables
                ],  # fmt: skip
            }
            for d in r.hits
        ],
    }
