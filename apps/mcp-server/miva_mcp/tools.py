"""MCP tool declarations. Each tool is a thin wrapper that builds an `ActionRequest` and hands it to the
dispatcher. No tool body may call an adapter directly; adapters are only reachable via the registry.

TODO(day4): declare the remaining tools from policies/actions.yaml with typed args.
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from miva_contracts import ActionRequest

from .dispatcher import Dispatcher


def register_tools(server: MCPServer, dispatcher: Dispatcher) -> None:
    @server.tool(description="Read A/B asset status for a scheduled programme. Read-only.")
    async def get_asset_status(incident_id: str, channel: str, program_id: str) -> dict:
        req = ActionRequest(
            incident_id=incident_id,
            tool="get_asset_status",
            args={"channel": channel, "program_id": program_id},
            requested_by="mcp-client",
        )
        return (await dispatcher.request(req)).model_dump(mode="json")
