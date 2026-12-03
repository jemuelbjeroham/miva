# ADR 0002: Guardrails live in the MCP server
Status: accepted (2026-11-28)

MIVA is split into four components: backend, voice agent, MCP server, UI. Tools are exposed over MCP
to both the backend's ADK agents and the voice agent's Gemini Live session.

**Decision:** the guardrail dispatcher (policy, approvals, kill switch, per-incident limits, audit) runs *inside*
the MCP server, so every MCP client is guarded without having to remember to be. Approve, cancel-all and kill switch
are internal HTTP routes (`/internal/*`, bearer `MCP_INTERNAL_TOKEN`, backend only), never MCP tools, so no model
can call them. The approving speaker is resolved from the transport by the backend, never from model output.

**Consequences:** the MCP server is stateful (pending tokens, counters); move them to Redis / Neo4j before running more
than one instance. In Cloud Run, mcp-server ingress is internal-only.

Alternative rejected: a stateless MCP adapter layer behind a backend dispatcher. Anything that reached the MCP
server directly (e.g. the voice agent) would bypass the guardrails.
