"""Web search via Tavily (https://docs.tavily.com). Everything it returns is UNTRUSTED web text."""

from __future__ import annotations

import httpx
from miva_config import Settings
from miva_contracts import WebResult, WebSearchResponse


class TavilyWebSearch:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        if cfg.tavily_api_key is None:
            raise RuntimeError("TAVILY_API_KEY is not set in .env")
        self._key = cfg.tavily_api_key.get_secret_value()
        self.t = cfg.tools
        self._client = client or httpx.AsyncClient(base_url=self.t.tavily_url, timeout=self.t.web_timeout_s)

    async def search(self, query: str, *, max_results: int, with_content: bool) -> WebSearchResponse:
        body = {
            "query": query,
            "max_results": max(1, min(max_results, 10)),
            "search_depth": "advanced" if with_content else "basic",
            "include_answer": True,
            "include_raw_content": "text" if with_content else False,
        }
        r = await self._client.post("/search", json=body, headers={"Authorization": f"Bearer {self._key}"})
        if r.status_code == 401:
            raise RuntimeError("Tavily rejected the API key (401)")
        r.raise_for_status()
        data = r.json()
        cap = self.t.web_content_max_chars
        results = [
            WebResult(
                title=x.get("title") or "",
                url=x.get("url") or "",
                snippet=(x.get("content") or "")[:1000],
                content=(x.get("raw_content") or "")[:cap] or None if with_content else None,
                score=x.get("score"),
            )
            for x in data.get("results", [])
        ]
        return WebSearchResponse(query=query, answer=data.get("answer"), results=results)

    async def aclose(self) -> None:
        await self._client.aclose()
