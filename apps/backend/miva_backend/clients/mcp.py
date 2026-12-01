"""Backend -> MIVA MCP server. Every tool the backend's agents use goes through here, so it passes the
MCP dispatcher's policy, limits, kill switch and audit (CLAUDE.md rule 2).

- `ToolCaller`: what agents depend on (tests inject a fake).
- `McpToolClient`: MCP streamable HTTP client to `{mcp_url}/mcp`; one connection, reopened after a failure.
- `MCPInternalClient` (approvals / cancel / kill switch over `/internal/*`): TODO with the approval pipeline.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any, Protocol

from miva_contracts import ActionResult
from miva_observability import get_logger

log = get_logger(__name__)


class ToolCaller(Protocol):
    async def call(self, tool: str, incident_id: str, args: dict[str, Any]) -> ActionResult: ...


class ToolCatalog(ToolCaller, Protocol):
    """A caller that can also say which tools its endpoint offers (name -> JSON input schema)."""

    async def schemas(self) -> dict[str, dict[str, Any]]: ...


class NoTools:
    """A catalog with no tools (tests that fake the backend's tools but not the executor's): every step is manual."""

    async def schemas(self) -> dict[str, dict[str, Any]]:
        return {}

    async def call(self, tool: str, incident_id: str, args: dict[str, Any]) -> ActionResult:
        return ActionResult(ok=False, tool=tool, error="no tools configured", status="denied")


class McpToolClient:
    def __init__(self, url: str, timeout_s: float = 40.0, client_factory=None) -> None:
        self.url = url.rstrip("/") + ("" if url.rstrip("/").endswith("/mcp") else "/mcp")
        self.timeout_s, self._factory = timeout_s, client_factory
        self._client = None
        self._lock = asyncio.Lock()

    async def _connect(self):
        async with self._lock:
            if self._client is None:
                if self._factory is not None:
                    client = self._factory()
                else:
                    from mcp import Client

                    client = Client(self.url, read_timeout_seconds=self.timeout_s)
                await client.__aenter__()
                self._client = client
            return self._client

    async def schemas(self) -> dict[str, dict[str, Any]]:
        """The tools this agent's endpoint declares (only the ones tool_access.yaml gives it). Empty if unreachable."""
        try:
            client = await self._connect()
            tools = (await asyncio.wait_for(client.list_tools(), self.timeout_s)).tools
        except Exception as e:  # noqa: BLE001
            log.warning("mcp tool list failed", extra={"url": self.url, "error": repr(e)[:200]})
            await self._drop()
            return {}
        return {t.name: dict(t.input_schema or {}) for t in tools}

    async def call(self, tool: str, incident_id: str, args: dict[str, Any]) -> ActionResult:
        try:
            client = await self._connect()
            res = await asyncio.wait_for(client.call_tool(tool, {**args, "incident_id": incident_id}), self.timeout_s)
        except TimeoutError:
            return ActionResult(ok=False, tool=tool, error=f"{tool} timed out")
        except Exception as e:  # noqa: BLE001 - transport failure is a result for the agent, not a crash
            # One line: an unreachable server is expected locally and must not flood the logs with a traceback.
            log.warning("mcp call failed", extra={"tool": tool, "incident_id": incident_id, "error": repr(e)[:300]})
            log.debug("mcp call failed (detail)", exc_info=True)
            await self._drop()
            return ActionResult(ok=False, tool=tool, error=f"MCP unreachable: {type(e).__name__}")
        text = "".join(getattr(c, "text", "") for c in res.content)
        if res.is_error:
            return ActionResult(ok=False, tool=tool, error=text[:500] or "tool error")
        try:
            return ActionResult.model_validate(json.loads(text))
        except ValueError:
            return ActionResult(ok=False, tool=tool, error="unreadable tool result")

    async def _drop(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            with contextlib.suppress(Exception):
                await client.__aexit__(None, None, None)

    async def aclose(self) -> None:
        await self._drop()
