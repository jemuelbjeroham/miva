"""MIVA MCP server entrypoint.

- /mcp          MCP streamable-HTTP endpoint (tools for the backend's ADK agents and the voice agent)
- /internal/*   approvals, cancel, kill switch (backend only, bearer token)
- /healthz

Run: uv run --package miva-mcp-server uvicorn miva_mcp.main:app --port 8020
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from miva_config import Settings, settings
from miva_observability import Observability

from .audit import AuditLog
from .dispatcher import Dispatcher
from .guardrails.approvals import ApprovalStore
from .guardrails.policy_engine import PolicyEngine
from .internal_api import build_router
from .registry import ToolRegistry
from .tools import register_tools


def build_dispatcher(cfg: Settings) -> Dispatcher:
    registry = ToolRegistry()  # TODO(day1-2): register simulator adapters from adapters/simulator.py
    return Dispatcher(
        PolicyEngine.from_dir(cfg.policy_dir),
        registry,
        ApprovalStore(cfg.approval_token_ttl_seconds),
        AuditLog(),
        cfg.agent_actions_enabled,
        cfg.max_actions_per_incident,
    )


def create_app(cfg: Settings | None = None, *, observability: bool = True) -> FastAPI:
    cfg = cfg or settings()
    dispatcher = build_dispatcher(cfg)
    server = MCPServer("miva", instructions="MIVA broadcast-ops tools. Every call is policy-checked and audited.")
    register_tools(server, dispatcher)
    mcp_app = server.streamable_http_app(host=cfg.mcp_host)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            if observability:
                await stack.enter_async_context(Observability("mcp-server", cfg))
            await stack.enter_async_context(server.session_manager.run())
            yield

    app = FastAPI(title="MIVA MCP server", lifespan=lifespan)
    app.state.dispatcher = dispatcher

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    token = cfg.mcp_internal_token.get_secret_value() if cfg.mcp_internal_token else ""
    app.include_router(build_router(dispatcher, token))
    app.mount("/", mcp_app)  # serves /mcp; mounted last so the routes above win
    return app


app = create_app()
