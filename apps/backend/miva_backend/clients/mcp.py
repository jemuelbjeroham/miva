"""Backend clients for the MIVA MCP server.

- Agents (ADK) use the MCP endpoint `{MCP_URL}/mcp` as a toolset; every call is guarded inside the MCP server.
- `MCPInternalClient` posts approvals / cancels / kill switch to `{MCP_URL}/internal/*` with the shared token.
TODO(day4)
"""
