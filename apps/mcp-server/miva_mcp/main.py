"""MIVA MCP server entrypoint.

- /agents/<agent>/mcp   MCP streamable-HTTP endpoint per agent (backend, meeting, operator, sre). Each agent sees
                        only the tools policies/tool_access.yaml gives it; the endpoint is the caller's identity.
- /phone/agents/<agent>/mcp
                        miva-phone-mcp: the paired phone's tools (phone edge), for each agent granted any of them.
                        Same dispatcher, so the same access, tiers, approvals, kill switch, limits and audit.
- /internal/*           approvals, cancel, kill switch (backend only, bearer token)
- /healthz

Run: uv run --package miva-mcp-server uvicorn miva_mcp.main:app --port 8020
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from miva_config import Settings, settings
from miva_contracts import ActionRequest, ActionResult, Approval
from miva_contracts.console import ActionRecord
from miva_observability import Observability, get_logger

from .adapters.call_desk import MivaWssCallDesk
from .adapters.google_calendar import GoogleCalendarScheduler
from .adapters.knowledge import BackendKnowledge
from .adapters.operator_desk import BackendOperatorDesk
from .adapters.pager import SimulatedPager
from .adapters.phone import CallerAgentPhone, SimulatedPhone
from .adapters.phone_edge import EdgeHandset
from .adapters.simulator import SimulatorEstate
from .adapters.tavily import TavilyWebSearch
from .adapters.ticketing import build_ticketing
from .adapters.troubleshooter import BackendTroubleshooter
from .adapters.voice_agent import VoiceAgentMeetingRoom
from .audit import AuditLog
from .bindings import MivaAdapters, bind_miva_tools
from .dispatcher import Dispatcher
from .guardrails.access import ToolAccess
from .guardrails.approvals import ApprovalStore
from .guardrails.policy_engine import PolicyEngine
from .internal_api import build_router
from .phone import PHONE_TOOLS, SERVER_NAME, bind_phone_tools, register_phone_tools
from .phone.tools import INSTRUCTIONS as PHONE_INSTRUCTIONS
from .registry import ToolRegistry
from .tools import register_tools

log = get_logger(__name__)


def default_adapters(cfg: Settings) -> MivaAdapters:
    """Concrete adapters (composition root). A missing key leaves that tool unconfigured, not the server down."""
    return MivaAdapters(
        web=TavilyWebSearch(cfg) if cfg.tavily_api_key else None,
        room=VoiceAgentMeetingRoom(cfg),
        scheduler=GoogleCalendarScheduler(cfg),
        tickets=build_ticketing(cfg),
        pager=SimulatedPager(),
        phone=CallerAgentPhone(cfg) if cfg.caller.enabled else SimulatedPhone(),
        desk=BackendOperatorDesk(cfg),
        pods=SimulatorEstate(cfg),
        troubleshooter=BackendTroubleshooter(cfg),
        knowledge=BackendKnowledge(cfg),
        handset=EdgeHandset(cfg) if cfg.phone_edge_token else None,
        call_desk=MivaWssCallDesk(cfg) if cfg.phone_audio_token else None,
    )


RECORDED_AGENTS = ("sre", "meeting")  # MIVA where a person asks for an action outside the plan


def action_recorder(desk) -> Callable[[ActionRequest, ActionResult, Approval], Awaitable[None]]:
    """After a person approved an action MIVA on the SRE console or a bridge asked for: put it on its incident
    (backend action log), so the close card, ticket and learning loop know what fixed it."""

    async def record(req: ActionRequest, res: ActionResult, approval: Approval) -> None:
        if req.requested_by not in RECORDED_AGENTS or desk is None:
            return
        out = res.output if isinstance(res.output, dict) else {}
        cleared = out.get("cleared_faults")
        result = (f"cleared {', '.join(map(str, cleared))}" if cleared else "done") if res.ok else (res.error or "")
        args = {k: v for k, v in req.args.items() if isinstance(v, str | int | float | bool) or v is None}
        await desk.record_action(ActionRecord(
            incident_hint=req.incident_id[:120], tool=req.tool, args=args, agent=req.requested_by,
            approved_by=approval.speaker.display_name[:200], ok=res.ok, result=result[:300] or None,
        ))  # fmt: skip

    return record


def build_dispatcher(cfg: Settings, adapters: MivaAdapters | None = None) -> Dispatcher:
    registry = ToolRegistry()  # TODO(day1-2): register simulator adapters from adapters/simulator.py
    a = adapters if adapters is not None else default_adapters(cfg)
    bind_miva_tools(registry, a)
    bind_phone_tools(registry, a.handset, a.call_desk)
    return Dispatcher(
        PolicyEngine.from_dir(cfg.policy_dir),
        registry,
        ApprovalStore(cfg.approval_token_ttl_seconds),
        AuditLog(),
        cfg.agent_actions_enabled,
        cfg.max_actions_per_incident,
        access=ToolAccess.from_dir(cfg.policy_dir),
        on_approved=action_recorder(a.desk),
    )


LOCAL_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*"]


def transport_security(cfg: Settings) -> TransportSecuritySettings | None:
    """The DNS-rebinding guard on a local MCP server: localhost plus `mcp_allowed_hosts` (MIVA's containers). None
    (the SDK's choice: no guard) when the server listens beyond localhost, e.g. in a container."""
    if cfg.mcp_host not in ("127.0.0.1", "localhost", "::1"):
        return None
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[*LOCAL_HOSTS, *cfg.mcp_allowed_hosts],
        allowed_origins=[f"http://{h}" for h in LOCAL_HOSTS],
    )


def create_app(
    cfg: Settings | None = None, *, observability: bool = True, adapters: MivaAdapters | None = None
) -> FastAPI:
    cfg = cfg or settings()
    dispatcher = build_dispatcher(cfg, adapters)
    access = dispatcher.access
    assert access is not None
    servers: dict[str, MCPServer] = {}
    for agent in access.agents:
        server = MCPServer(
            f"miva-{agent}", instructions="MIVA broadcast-ops tools. Every call is policy-checked and audited."
        )
        register_tools(server, dispatcher, agent, access.tools_for(agent) - PHONE_TOOLS)
        servers[agent] = server
    phone_servers: dict[str, MCPServer] = {}  # miva-phone-mcp, only for agents granted a phone tool
    for agent in access.agents:
        if granted := access.tools_for(agent) & PHONE_TOOLS:
            server = MCPServer(SERVER_NAME, instructions=PHONE_INSTRUCTIONS)
            register_phone_tools(server, dispatcher, agent, granted)
            phone_servers[agent] = server

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            if observability:
                await stack.enter_async_context(Observability("mcp-server", cfg))
            for server in [*servers.values(), *phone_servers.values()]:
                await stack.enter_async_context(server.session_manager.run())
            log.info("mcp server ready", extra={"agents": list(servers), "phone_agents": list(phone_servers)})
            yield

    app = FastAPI(title="MIVA MCP server", lifespan=lifespan)
    app.state.dispatcher = dispatcher
    app.state.mcp_servers = servers
    app.state.phone_mcp_servers = phone_servers

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    token = cfg.mcp_internal_token.get_secret_value() if cfg.mcp_internal_token else ""
    app.include_router(build_router(dispatcher, token))
    security = transport_security(cfg)
    for agent, server in servers.items():  # mounted last so the routes above win
        app.mount(f"/agents/{agent}", server.streamable_http_app(host=cfg.mcp_host, transport_security=security))
    for agent, server in phone_servers.items():  # -> /phone/agents/<agent>/mcp
        app.mount(f"/phone/agents/{agent}", server.streamable_http_app(host=cfg.mcp_host, transport_security=security))
    return app


app = create_app()
