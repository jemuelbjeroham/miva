"""Tools for Gemini Live, served by the MIVA MCP server (the only path to tools: policy, limits, audit live there).

- The tool list comes from the MCP server at runtime; nothing here decides what a tool may do.
- `incident_id` is stripped from every schema and filled in by code: the model never chooses which incident or
  meeting a call is filed under.
- Every tool output is fenced as untrusted before the model sees it (web pages, chat messages, screen text).
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import logging
from dataclasses import dataclass
from typing import Any, Protocol

from miva_contracts.untrusted import fence_untrusted

log = logging.getLogger(__name__)

CLIENT_ARG = "incident_id"
OUTPUT_MAX_CHARS = 12_000


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema (object)


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


class Toolbox(Protocol):
    async def specs(self) -> list[ToolSpec]: ...
    async def call(self, call: ToolCall) -> dict[str, Any]: ...
    async def aclose(self) -> None: ...


class NoTools:
    async def specs(self) -> list[ToolSpec]:
        return []

    async def call(self, call: ToolCall) -> dict[str, Any]:
        return {"ok": False, "error": "no tools are available"}

    async def call_raw(self, call: ToolCall) -> dict[str, Any]:
        return await self.call(call)

    async def aclose(self) -> None:
        pass


def model_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """The tool's input schema minus the client-filled argument."""
    s = copy.deepcopy(schema)
    s.get("properties", {}).pop(CLIENT_ARG, None)
    if CLIENT_ARG in s.get("required", []):
        s["required"] = [r for r in s["required"] if r != CLIENT_ARG]
    s.pop("title", None)
    return s


def for_model(tool: str, result: dict[str, Any]) -> dict[str, Any]:
    """Shape an ActionResult for Gemini: status fields as-is, the output fenced as untrusted data."""
    out: dict[str, Any] = {"ok": bool(result.get("ok")), "status": result.get("status", "done")}
    if result.get("error"):
        out["error"] = str(result["error"])[:500]
    if result.get("output"):
        out["output"] = fence_untrusted(json.dumps(result["output"], ensure_ascii=False), tool, OUTPUT_MAX_CHARS)
    return out


class McpToolbox:
    """MCP client over streamable HTTP. Connects lazily; if the server is down MIVA still talks, without tools."""

    def __init__(self, url: str, incident_id: str, *, timeout_s: float = 40.0, client_factory=None) -> None:
        self.url, self.incident_id, self.timeout_s = url, incident_id, timeout_s
        self._factory = client_factory
        self._client = None
        self._specs: list[ToolSpec] | None = None
        self._lock = asyncio.Lock()

    def _new_client(self):
        if self._factory is not None:
            return self._factory()
        from mcp import Client

        return Client(self.url, read_timeout_seconds=self.timeout_s)

    async def _connect(self):
        async with self._lock:
            if self._client is None:
                client = self._new_client()
                await client.__aenter__()
                self._client = client
            return self._client

    async def specs(self) -> list[ToolSpec]:
        if self._specs is not None:
            return self._specs
        try:
            client = await self._connect()
            tools = (await client.list_tools()).tools
        except Exception:
            log.warning("MCP server unreachable at %s: MIVA runs without tools", self.url, exc_info=True)
            await self._drop()
            return []
        self._specs = [ToolSpec(t.name, t.description or "", model_schema(t.input_schema)) for t in tools]
        log.info("tools loaded", extra={"tools": [s.name for s in self._specs]})
        return self._specs

    async def call(self, call: ToolCall) -> dict[str, Any]:
        """The result shaped for the model: the output fenced as untrusted data."""
        res = await self.call_raw(call)
        return for_model(call.name, res) if "status" in res or "output" in res else res

    async def call_raw(self, call: ToolCall) -> dict[str, Any]:
        """The ActionResult as the MCP server returned it (for code that reads typed outputs, e.g. a ticket)."""
        known = {s.name for s in await self.specs()}
        if call.name not in known:
            return {"ok": False, "error": f"unknown tool '{call.name}'"}
        args = {k: v for k, v in call.args.items() if k != CLIENT_ARG} | {CLIENT_ARG: self.incident_id}
        try:
            client = await self._connect()
            res = await asyncio.wait_for(client.call_tool(call.name, args), self.timeout_s)
        except TimeoutError:
            return {"ok": False, "error": f"{call.name} timed out"}
        except Exception as e:  # noqa: BLE001 - transport failure is a result the model must hear about
            log.warning("tool call failed", extra={"tool": call.name}, exc_info=True)
            await self._drop()
            return {"ok": False, "error": f"{call.name} failed: {type(e).__name__}"}
        text = "".join(getattr(c, "text", "") for c in res.content)
        if res.is_error:
            return {"ok": False, "error": text[:500] or "tool error"}
        try:
            return json.loads(text)
        except (ValueError, TypeError):
            return {"ok": True, "output": {"text": text}}

    async def _drop(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            with contextlib.suppress(Exception):
                await client.__aexit__(None, None, None)

    async def aclose(self) -> None:
        await self._drop()


class CompositeToolbox:
    """Several MCP endpoints as one toolbox (the SRE console: its agent endpoint + its miva-phone-mcp endpoint).
    Each call goes to the endpoint that lists the tool; an endpoint that is down only takes its own tools away."""

    def __init__(self, *boxes: McpToolbox) -> None:
        self.boxes = boxes
        self._owner: dict[str, McpToolbox] = {}

    async def specs(self) -> list[ToolSpec]:
        out: list[ToolSpec] = []
        for box in self.boxes:
            for s in await box.specs():
                if s.name not in self._owner:
                    self._owner[s.name] = box
                    out.append(s)
        return out

    async def _box(self, name: str) -> McpToolbox | None:
        if name not in self._owner:
            await self.specs()
        return self._owner.get(name)

    async def call(self, call: ToolCall) -> dict[str, Any]:
        box = await self._box(call.name)
        return await box.call(call) if box else {"ok": False, "error": f"unknown tool '{call.name}'"}

    async def call_raw(self, call: ToolCall) -> dict[str, Any]:
        box = await self._box(call.name)
        return await box.call_raw(call) if box else {"ok": False, "error": f"unknown tool '{call.name}'"}

    async def aclose(self) -> None:
        for box in self.boxes:
            await box.aclose()
