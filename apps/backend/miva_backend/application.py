"""Composition root for the backend: the only place that picks concrete classes.

    async with BackendApp() as backend:   # builds everything, starts the detector tick, health poll, relay
        await backend.ingest(event)

Anything can be overridden (tests pass in-memory stores and fake models / tools). Components without their
external service degrade instead of failing: no TYPESAFE_API_KEY -> Gemini severity fallback -> rule floor;
no Gemini -> template brief / runbook plan; Redis down -> in-memory state (logged as an error).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from datetime import datetime
from typing import Any

import yaml
from miva_auth.policy import AccessPolicy
from miva_auth.tokens import signing_key
from miva_config import Settings, settings
from miva_contracts import HealthSample, LogEvent
from miva_contracts.console import ConsoleEvent
from miva_graph.client import GraphClient
from miva_graph.embedding import GeminiEmbedder
from miva_observability import get_logger

from .actions.log import ActionLog
from .activity.feed import Activity, ActivityLog, MemoryActivityLog, RedisActivityLog
from .agents.caller_agent import CallerAgent
from .agents.compaction_agent import CompactionAgent, Limits
from .agents.evidence import EvidenceGatherer
from .agents.executor_agent import ExecutorAgent, ExecutorLimits
from .agents.llm import StructuredLLM, agent_llm, gemini_available
from .agents.meeting_manager import MeetingManager
from .agents.router_agent import RouterAgent
from .agents.scribe_agent import ScribeAgent
from .agents.summarizer import Summarizer
from .agents.troubleshooting_agent import TroubleshootingAgent
from .approvals import ApprovalRelay, ApprovalWaiters, console_seat
from .auth.service import AuthService
from .auth.sessions import MemorySessions, RedisSessions
from .auth.sso import DisabledSso, OidcSso, SsoError, SsoProvider
from .auth.users import MemoryUserStore, Neo4jUserStore
from .classifiers.handoff import HandoffRouter
from .classifiers.jev_client import JevClient
from .classifiers.severity import SeverityClassifier
from .clients.knowledge import KnowledgeIngestClient, KnowledgeIngestion
from .clients.mcp import McpToolClient, NoTools, ToolCaller, ToolCatalog
from .clients.mcp_internal import ApprovalGateway, MCPInternalClient
from .clients.voice import VoiceAgentClient
from .closing.desk import CloseDesk
from .console.history import MemoryHistory, RedisHistory, UserHistory
from .console.overview import SreOverview
from .console.rosters import MemoryRosters, RedisRosters
from .context.engine import ContextEngine
from .context.profiles import load_profiles
from .conversations.scheduler import CompactionScheduler
from .conversations.service import ChatPolicy, Conversations
from .conversations.store import ConversationStore, MemoryConversationStore, RedisConversationStore
from .correlator.engine import Correlator
from .correlator.rules import CorrelationRules
from .detector.engine import DetectorEngine
from .detector.rule_editor import RuleEditor
from .detector.rules import load_rules
from .events.bus import EventBus
from .graphstore.alarms import MemoryAlarmRepo, Neo4jAlarmRepo
from .graphstore.durable import DurableStateStore
from .graphstore.history import IncidentHistory, MemoryIncidentHistory
from .graphstore.neo4j_history import Neo4jIncidentHistory
from .graphstore.topology import MemoryTopologyRepo, Neo4jTopologyRepo
from .ingest.health_poller import HealthPoller
from .ingest.topology_loader import SimulatorInventory, TopologyLoader, TopologySource
from .ingest.window import EventWindow, health_to_event, utcnow
from .learning.memory import IncidentMemory, LocalIncidentMemory
from .multiviewer.feed import MultiviewerFeed, SimulatorMultiviewer
from .multiviewer.wall import OperatorWall
from .notify.alerts import AlertNotifier
from .operator.context import OperatorContext
from .operator.desk import OperatorDesk
from .operator.oncall import OnCallPager, OnCallRoster
from .orchestrator.controller import Budgets, IncidentController, SignalOutcome
from .orchestrator.handoff import HandoffDesk
from .orchestrator.policy import Policy
from .phone_calls.controls import PhoneControlsDesk
from .phone_calls.owner import OwnerReplies
from .phone_calls.store import MemoryPhoneCallStore, PhoneCallStore, RedisPhoneCallStore
from .phone_events.store import MemoryPhoneEventStore, PhoneEventStore, RedisPhoneEventStore
from .rag.access import KnowledgeAccess
from .rag.index import KnowledgeIndex
from .rag.local_index import LocalKnowledgeIndex
from .rag.neo4j_index import Neo4jKnowledgeIndex
from .rag.reranker import CrossEncoderReranker, LexicalReranker, Reranker
from .rag.retriever import KnowledgeRetriever
from .rag.store import KnowledgeBase, LocalKnowledgeBase
from .state.archive import HistoryArchive, IncidentArchive, MemoryArchive, NullArchive
from .state.redis_store import RedisStateStore
from .state.store import MemoryStateStore, StateStore
from .tickets.desk import TicketDesk
from .tickets.gateway import TicketGateway
from .tickets.matcher import CrossEncoderMatcher, IssueMatcher, LexicalMatcher
from .triage.desk import TriageDesk
from .triage.gate import DuplicateGate
from .triage.notices import MemoryNotices, Notices, RedisNotices
from .watcher.lock import LocalLock, RedisLeaderLock
from .watcher.watcher import IncidentWatcher

log = get_logger(__name__)
_UNSET: Any = object()


def tool_tiers(cfg: Settings) -> dict[str, str]:
    tools = yaml.safe_load((cfg.policy_dir / "actions.yaml").read_text())["tools"]
    return {name: str(spec.get("tier")) for name, spec in tools.items()}


def known_tools(cfg: Settings) -> set[str]:
    return {name for name, tier in tool_tiers(cfg).items() if tier != "forbidden"}


class BackendApp:
    def __init__(
        self,
        cfg: Settings | None = None,
        *,
        store: StateStore | None = None,
        archive: IncidentArchive | None = None,
        jev: Any = _UNSET,
        llms: dict[str, StructuredLLM | None] | None = None,
        tools: ToolCaller | None = None,
        voice: Any = _UNSET,
        knowledge: KnowledgeBase | None = None,
        incidents: IncidentMemory | None = None,
        matcher: IssueMatcher | None = None,
        approvals: ApprovalGateway | None = None,
        conversations: ConversationStore | None = None,
        executor_tools: ToolCatalog | None = None,
        activity: ActivityLog | None = None,
        multiviewer: MultiviewerFeed | None = None,
        knowledge_ingestion: Any = _UNSET,
        retriever: Any = _UNSET,  # KnowledgeRetriever | None (None: no retrieval at all)
        history: Any = _UNSET,  # IncidentHistory | None (None: no durable history)
        graph: Any = _UNSET,  # GraphClient | None (None: no Neo4j)
        topology_source: TopologySource | None = None,  # default: the simulator's inventory
        phone_controls: PhoneControlsDesk | None = None,  # default: the MCP internal route + miva-wss over HTTP
        clock: Callable[[], datetime] = utcnow,
        background: bool = True,
    ) -> None:
        self.cfg = cfg or settings()
        self._overrides = dict(store=store, archive=archive, jev=jev, llms=llms, tools=tools, voice=voice)
        self.knowledge_override, self.clock, self.background = knowledge, clock, background
        self.incidents_override = incidents
        self.matcher_override = matcher
        self.approvals_override = approvals
        self.phone_controls_override = phone_controls
        self.conversations_override = conversations
        self.executor_tools_override, self.activity_override = executor_tools, activity
        self.multiviewer_override = multiviewer
        self.knowledge_ingestion_override = knowledge_ingestion
        self.retriever_override = retriever
        self.history_override, self.graph_override = history, graph
        self.topology_source_override = topology_source
        self._tasks: list[asyncio.Task] = []
        self._closers: list[Callable] = []

    # ------------------------------------------------------------------ build
    async def _store(self) -> StateStore:
        if self._overrides["store"] is not None:
            return self._overrides["store"]
        s = self.cfg.state
        if s.backend == "memory":
            return MemoryStateStore(s.timeline_max, self.cfg.detector.correlate_s)
        store = RedisStateStore.from_url(
            s.redis_url,
            prefix=s.key_prefix,
            open_ttl_s=s.open_ttl_s,
            timeline_max=s.timeline_max,
            correlate_s=self.cfg.detector.correlate_s,
        )
        try:
            await asyncio.wait_for(store.r.ping(), 2)
            return store
        except Exception:  # noqa: BLE001
            log.error("Redis unreachable at %s: using in-memory incident state (single process only)", s.redis_url)
            await store.close()
            return MemoryStateStore(s.timeline_max, self.cfg.detector.correlate_s)

    async def _graph(self) -> GraphClient | None:
        """One Neo4j client for the whole backend (history, topology, alarms, retrieval). None: not configured.
        Unreachable at startup: kept anyway (the driver reconnects); history writes queue until it answers."""
        if self.graph_override is not _UNSET:
            return self.graph_override
        cfg = self.cfg
        wanted = cfg.state.history == "neo4j" or cfg.knowledge.retrieval == "neo4j"
        if not wanted or cfg.neo4j_password is None:
            log.warning("no Neo4j configured (NEO4J_PASSWORD): no durable incident history, no graph knowledge")
            return None
        graph = GraphClient.from_settings(cfg)
        try:
            await graph.__aenter__()
            await graph.ensure_schema(cfg.knowledge.embedding_dim)
            self.graph_up = True
        except Exception as e:  # noqa: BLE001
            log.error("Neo4j unreachable at startup: history writes queue until it answers", extra={"error": str(e)})
        self._closers.append(lambda: graph.__aexit__(None, None, None))
        return graph

    async def _auth(self, inner: StateStore) -> AuthService:
        """Sign-in: users in the graph (memory without one), sessions in Redis (memory without it)."""
        cfg, a = self.cfg, self.cfg.auth
        use_graph = a.store == "neo4j" or (a.store == "auto" and self.graph is not None and self.graph_up)
        users = Neo4jUserStore(self.graph) if use_graph and self.graph is not None else MemoryUserStore()
        sessions = (
            RedisSessions(inner.r, prefix=cfg.state.key_prefix)
            if isinstance(inner, RedisStateStore)
            else MemorySessions(self.clock)
        )
        token = cfg.meet_bot_token.get_secret_value() if cfg.meet_bot_token else None
        key, source = signing_key(cfg.auth_secret.get_secret_value() if cfg.auth_secret else None, token)
        if source.startswith("ephemeral") and a.enabled:
            log.warning("no AUTH_SECRET: voice / chat tickets only work in this process", extra={"key": source})
        sso: SsoProvider = DisabledSso()
        if a.sso_enabled:
            try:
                secret = cfg.sso_client_secret.get_secret_value() if cfg.sso_client_secret else None
                sso = OidcSso(a, secret)
            except SsoError as e:
                log.error("SSO is enabled but not configured: local sign-in only", extra={"error": str(e)})
        auth = AuthService(users, sessions, self.access_policy, a, key=key, sso=sso, clock=self.clock)
        if a.enabled:
            await auth.bootstrap()
        log.info("auth", extra={"enabled": a.enabled, "users": users.name, "key": source, "sso": sso.enabled})
        return auth

    def _history(self) -> IncidentHistory | None:
        if self.history_override is not _UNSET:
            return self.history_override
        kind = self.cfg.state.history
        if kind == "memory":
            return MemoryIncidentHistory()
        if kind == "neo4j" and self.graph is not None:
            return Neo4jIncidentHistory(self.graph, access_level=self.cfg.knowledge.incident_access_level)
        return None

    def _archive(self) -> IncidentArchive:
        if self._overrides["archive"] is not None:
            return self._overrides["archive"]
        if isinstance(self.store, DurableStateStore):
            return HistoryArchive(self.store)
        return MemoryArchive() if self.cfg.state.history == "memory" else NullArchive()

    def _incidents(self) -> IncidentMemory:
        if self.incidents_override is not None:
            return self.incidents_override
        a = self.cfg.agents
        return (
            LocalIncidentMemory.load(a.incident_memory_path) if a.incident_memory == "jsonl" else LocalIncidentMemory()
        )

    def _matcher(self) -> IssueMatcher:
        if self.matcher_override is not None:
            return self.matcher_override
        t = self.cfg.ticketing
        lexical = LexicalMatcher(t.lexical_match_threshold)
        if t.matcher == "lexical":
            return lexical
        return CrossEncoderMatcher(self.cfg.ticket_matcher_model, t.match_threshold, lexical)

    def _conversation_store(self) -> ConversationStore:
        if self.conversations_override is not None:
            return self.conversations_override
        if isinstance(self.store, RedisStateStore):  # same Redis as the incident state
            return RedisConversationStore(self.store.r, prefix=self.cfg.state.key_prefix)
        return MemoryConversationStore()

    def _activity_log(self) -> ActivityLog:
        if self.activity_override is not None:
            return self.activity_override
        keep, per = self.cfg.activity.keep, self.cfg.activity.per_incident
        store = getattr(self.store, "inner", self.store)  # the durable store wraps the Redis one
        if isinstance(store, RedisStateStore):  # every backend instance streams the same feed (survives restarts)
            return RedisActivityLog(store.r, prefix=self.cfg.state.key_prefix, keep=keep, per_incident=per)
        return MemoryActivityLog(keep, per)

    def _phone_events(self) -> PhoneEventStore:
        """What the phone events listener (its own process) recorded: read here, written there. Memory without Redis
        (nothing is heard then)."""
        inner = self.store.inner if isinstance(self.store, DurableStateStore) else self.store
        if isinstance(inner, RedisStateStore):
            return RedisPhoneEventStore(inner.r, prefix=self.cfg.state.key_prefix, keep=self.cfg.phone_listener.keep)
        return MemoryPhoneEventStore(self.cfg.phone_listener.keep)

    def _phone_calls(self) -> PhoneCallStore:
        """The calls MIVA's caller agent is on (miva-wss reports them): Redis when the state store is Redis."""
        inner = self.store.inner if isinstance(self.store, DurableStateStore) else self.store
        if isinstance(inner, RedisStateStore):
            return RedisPhoneCallStore(inner.r, prefix=self.cfg.state.key_prefix)
        return MemoryPhoneCallStore()

    def _llm(self, role: str) -> StructuredLLM | None:
        """The agent's model from config (`models.<role>`: primary + fallback, Gemini or OpenAI), or the test's."""
        llms = self._overrides["llms"]
        if llms is not None:
            return llms.get(role)
        return agent_llm(role, self.cfg)

    async def __aenter__(self) -> BackendApp:
        cfg = self.cfg
        self.policy = Policy.load(cfg.policy_dir)
        self.graph_up = False
        self.graph = await self._graph()
        inner = await self._store()
        self.history = self._history()
        if self.history is not None:
            durable = DurableStateStore(inner, self.history, retry_s=cfg.state.history_retry_s)
            self.store = durable
            if cfg.state.recover_on_start and (self.graph_up or self.history.name != "neo4j"):
                try:
                    await durable.recover()
                except Exception:  # noqa: BLE001 - recovery is best effort; the live flow starts anyway
                    log.error("incident recovery from the graph failed", exc_info=True)
        else:
            self.store = inner
        self._closers.append(self.store.close)
        self.archive = self._archive()
        self.access_policy = AccessPolicy.load(cfg.policy_dir)
        self.auth = await self._auth(inner)
        self.bus = EventBus()
        self.window = EventWindow(cfg.detector.window_s, cfg.detector.max_events_per_channel, self.clock)
        self.engine = DetectorEngine(load_rules(cfg.policy_dir / "detection_rules.yaml"), self.window, self.clock)

        jev = self._overrides["jev"]
        if jev is _UNSET:
            jev = (
                JevClient(
                    cfg.typesafe_api_key.get_secret_value(), cfg.typesafe_api_base, cfg.jev_model, cfg.jev_timeout_s
                )
                if cfg.typesafe_api_key
                else None
            )
            if jev is not None:
                self._closers.append(jev.aclose)
        classifier = SeverityClassifier(jev, self._llm("severity"), yes=cfg.jev_yes, no=cfg.jev_no)
        router = RouterAgent(self.policy, jev, self._llm("router"), yes=cfg.jev_yes, no=cfg.jev_no,
                             min_probability=cfg.routing_min_probability)  # fmt: skip

        tools = self._overrides["tools"]
        if tools is None:
            client = McpToolClient(cfg.mcp_agent_url("backend"), cfg.tools.live_tool_timeout_s)
            self._closers.append(client.aclose)
            tools = client
        voice = self._overrides["voice"]
        if voice is _UNSET:
            voice = VoiceAgentClient(cfg)
        knowledge = self.knowledge_override or LocalKnowledgeBase.from_dir(cfg.agents.knowledge_dir)
        a = cfg.agents

        # MIVA activity (the SRE console's live view) and the executor's approval waiters
        self.activity = Activity(self._activity_log(), self.bus.publish)
        self._closers.append(self.activity.log.close)
        self.waiters = ApprovalWaiters()
        self.phone_events = self._phone_events()  # the SRE console's phone events widget (temporary)
        self.phone_calls = self._phone_calls()  # the caller agent's calls: live transcript, owner requests
        self.owner_replies = OwnerReplies(self.cfg)  # the owner's Take / Busy -> miva-wss
        self._closers.append(self.owner_replies.aclose)
        self.phone_controls = self.phone_controls_override or PhoneControlsDesk(self.cfg)  # Bluetooth + auto-answer
        self._closers.append(self.phone_controls.aclose)

        self.alerts = AlertNotifier(self.store, self.bus)
        self.meeting = MeetingManager(
            self.store,
            tools,
            self.policy,
            llm=self._llm("meeting"),
            voice=voice,
            join_bridge=a.join_bridge,
        )
        self.incidents = self._incidents()
        self.retriever = await self._retriever(knowledge)
        kc = cfg.knowledge
        gatherer = EvidenceGatherer(
            self.window,
            self.retriever,
            log_lines=a.evidence_log_lines,
            past_k=kc.incident_k,
            past_candidates=kc.incident_candidates,
        )
        self.troubleshooting = TroubleshootingAgent(
            self.store,
            gatherer,
            known_tools(cfg),
            llm=self._llm("troubleshooting"),
            max_doc_searches=a.max_doc_searches,
            images_to_model=a.doc_images_to_model,
        )
        exec_tools = self.executor_tools_override
        if exec_tools is None and self._overrides["tools"] is not None:
            exec_tools = NoTools()  # tools are faked (tests): never reach a real MCP server from the executor
        if exec_tools is None:
            exec_client = McpToolClient(cfg.mcp_agent_url("executor"), cfg.tools.live_tool_timeout_s)
            self._closers.append(exec_client.aclose)
            exec_tools = exec_client
        self.executor = ExecutorAgent(
            self.store,
            exec_tools,
            waiters=self.waiters,
            tiers=tool_tiers(cfg),
            activity=self.activity,
            llm=self._llm("executor"),
            limits=ExecutorLimits(a.approval_wait_s, a.step_output_chars),
        )
        self.summarizer = Summarizer(self.store, self._llm("summarizer"), max_chars=a.transcript_max_chars)
        # T1: topology (graph + in-memory cache) and the correlator (no model)
        cc = cfg.correlator
        self.alarm_repo = Neo4jAlarmRepo(self.graph) if self.graph is not None else MemoryAlarmRepo()
        self.correlator = (
            Correlator(
                CorrelationRules.load(cfg.policy_dir / "correlation_rules.yaml"),
                self.window,
                self.alarm_repo,
                clock=self.clock,
                observe_s=cc.observe_s,
                episode_gap_s=cc.episode_gap_s,
            )  # fmt: skip
            if cc.enabled
            else None
        )
        source = self.topology_source_override
        if source is None and cc.topology_enabled:
            inventory = SimulatorInventory(cfg.simulator_url)
            self._closers.append(inventory.aclose)
            source = inventory
        self.topology_loader = (
            TopologyLoader(
                source,
                Neo4jTopologyRepo(self.graph) if self.graph is not None else MemoryTopologyRepo(),
                self.correlator.set_topology,
                refresh_s=cc.topology_refresh_s,
            )
            if source is not None and self.correlator is not None
            else None
        )
        if self.topology_loader is not None and self.topology_source_override is not None:
            await self.topology_loader.load_once()  # an injected source (tests) is loaded before the first signal

        self.roster = OnCallRoster.load(cfg.policy_dir)
        self.caller = CallerAgent(self.store, tools, self.policy, self.roster)
        self.controller = IncidentController(
            self.store,
            classifier,
            self.policy,
            alerts=self.alerts,
            meeting=self.meeting,
            troubleshooting=self.troubleshooting,
            archive=self.archive,
            summarizer=self.summarizer,
            incidents=self.incidents,
            knowledge=self._knowledge(),
            budgets=Budgets(
                a.alert_timeout_s,
                a.meeting_timeout_s,
                a.troubleshooting_timeout_s,
                a.summarizer_timeout_s,
                a.executor_timeout_s,
                caller_s=a.caller_timeout_s,
            ),
            executor=self.executor,
            activity=self.activity,
            execute_plans=a.execute_plans,
            max_replans=a.max_replans,
            correlator=self.correlator,
            caller=self.caller,
            router=router,
        )
        self.handoff = HandoffDesk(
            HandoffRouter(jev, yes=cfg.handoff.yes, no=cfg.handoff.no),
            self.store,
            self.controller,
            self.troubleshooting,
            self.activity,
        )
        self.rule_editor = RuleEditor(self.engine, self._llm("rule_editor"))
        # scribe: drafts from an approved summary (the rule editor checks + dry-runs its alert rule change)
        self.controller.scribe = ScribeAgent(self.store, self._llm("scribe"), self.policy,
                                             tools=frozenset(known_tools(cfg)), rules=self.rule_editor)  # fmt: skip

        # operator desk (console voice): tickets with a duplicate check, on-call pages, bridges, context
        op = cfg.operator
        self.matcher = self._matcher()
        await self.matcher.warm()  # cross-encoder weights into memory now, never on a ticket's critical path
        self.ticket_desk = TicketDesk(self.store, TicketGateway(tools), self.matcher)
        self.operator_desk = OperatorDesk(
            self.store,
            self.controller,
            self.ticket_desk,
            triage_wait_s=op.triage_wait_s,
            bridge_wait_s=op.bridge_wait_s,
        )
        self.oncall = OnCallPager(
            self.store,
            self.policy,
            self.roster,
            tools,
            dedupe_s=op.page_dedupe_s,
            clock=self.clock,
        )
        # duplicate check (new / duplicate / ask the SRE) + the always-running incident watcher
        redis = self.store.inner if isinstance(self.store, DurableStateStore) else self.store
        notice_store = (
            RedisNotices(redis.r, prefix=cfg.state.key_prefix, keep=cfg.triage.keep_notices)
            if isinstance(redis, RedisStateStore)
            else MemoryNotices(cfg.triage.keep_notices)
        )
        self.notices = Notices(notice_store, self.bus.publish, self.clock)
        self.rosters = RedisRosters(redis.r, prefix=cfg.state.key_prefix) if isinstance(redis, RedisStateStore) \
            else MemoryRosters()  # fmt: skip
        self.user_history = UserHistory(
            RedisHistory(redis.r, prefix=cfg.state.key_prefix)
            if isinstance(redis, RedisStateStore)
            else MemoryHistory(),
            self.clock,
        )
        gateway = TicketGateway(tools)
        self.triage = TriageDesk(
            self.controller,
            DuplicateGate(self.store, self.matcher, cfg.triage, jev=jev, tickets=gateway),
            self.notices,
            cfg.triage,
            tickets=self.ticket_desk,
            correlator=self.correlator,
            clock=self.clock,
        )
        if cfg.triage.enabled:
            self.controller.triage = self.triage
        self.controller.tickets = gateway  # a closed incident closes its ticket
        self.action_log = ActionLog(self.store, self.activity)
        self.close_desk = CloseDesk(
            self.store,
            self.controller,
            tickets=gateway,
            activity=self.activity,
            rosters=self.rosters,
            roster_stale_s=cfg.meet.roster_stale_s,
            clock=self.clock,
        )
        self.watcher = IncidentWatcher(
            self.store,
            cfg.watcher,
            controller=self.controller,
            correlator=self.correlator,
            notices=self.notices,
            triage=self.triage if cfg.triage.enabled else None,
            tickets=gateway,
            pager=self.oncall,
            closing=self.close_desk,
            lock=RedisLeaderLock(redis.r, f"{cfg.state.key_prefix}:leader:watcher", cfg.watcher.leader_ttl_s)
            if isinstance(redis, RedisStateStore)
            else LocalLock(),
            clock=self.clock,
        )
        self.operator_context = OperatorContext(self.store, self.window, max_lines=op.logs_max_lines)
        # the operator console's wall: the multiviewer's sources + MIVA's incidents and logs
        self.multiviewer = self.multiviewer_override or SimulatorMultiviewer(cfg.simulator_url)
        self._closers.append(self.multiviewer.aclose)
        self.wall = OperatorWall(self.multiviewer, self.store, self.window, rosters=self.rosters,
                                 roster_stale_s=cfg.meet.roster_stale_s)  # fmt: skip

        # human in the loop: console Approve / Reject -> MCP /internal/approvals (approver = the console seat)
        gateway = self.approvals_override
        if gateway is None:
            internal = MCPInternalClient(
                cfg.mcp_url, cfg.mcp_internal_token.get_secret_value() if cfg.mcp_internal_token else None
            )
            self._closers.append(internal.aclose)
            gateway = internal
        self.approval_relay = ApprovalRelay(gateway, console_seat("console:sre", op.sre_console_role), self.waiters)
        # the SRE console's snapshot (GET /sre/overview): incidents, bridges, waiting approvals, channels, KPIs
        self.sre_overview = SreOverview(
            self.store,
            self.activity.log,
            self.waiters.known,
            self.multiviewer.sources,
            actions_enabled=getattr(gateway, "actions_enabled", None),
            clock=self.clock,
            rosters=self.rosters,
            roster_stale_s=cfg.meet.roster_stale_s,
        )
        # the context engine: the live picture kept ready for the console agents, inserted per reply as needed
        self.context_engine = ContextEngine(
            self.sre_overview,
            load_profiles(cfg.policy_dir),
            cfg.context,
            store=self.store,
            operator_context=self.operator_context,
            notices=notice_store,
            clock=self.clock,
        )
        self.bus.listeners.append(lambda _frame: self.context_engine.invalidate())

        # console chat conversations: stored here, compacted by the compaction agent every 20 min and on close
        ch = cfg.chat
        self.conversation_store = self._conversation_store()
        self._closers.append(self.conversation_store.close)
        self.compaction_agent = CompactionAgent(
            self._llm("compaction"),
            Limits(ch.compaction_max_chars, ch.summary_max_chars, ch.title_max_chars, ch.description_max_chars),
        )
        self.conversations = Conversations(
            self.conversation_store,
            self.compaction_agent,
            bus=self.bus,
            policy=ChatPolicy(ch.keep_recent_turns, ch.compact_min_turns, ch.history_turns),
            clock=self.clock,
        )
        self.compaction = CompactionScheduler(
            self.conversations, interval_s=ch.compaction_interval_s, idle_close_s=ch.idle_close_s
        )

        if self.background:
            self._spawn(self.compaction.run(), "chat-compaction")
            self._spawn(self.context_engine.run(), "context-engine")
            if cfg.watcher.enabled:
                self._spawn(self.watcher.run(), "incident-watcher")
            if self.topology_loader is not None and self.topology_source_override is None:
                self._spawn(self.topology_loader.run(), "topology-loader")
            self._spawn(self._tick_loop(), "detector-tick")
            self._spawn(self._relay_changes(), "state-relay")
            if cfg.operator.multiviewer_enabled:
                self._spawn(self.multiviewer.run(), "multiviewer")
            if cfg.detector.health_poll_enabled:
                poller = HealthPoller(cfg.simulator_url, self.ingest_health, cfg.detector.health_poll_s)
                self._closers.append(poller.aclose)
                self._spawn(poller.run(), "health-poll")
        log.info(
            "backend ready",
            extra={
                "state": type(self.store).__name__,
                "archive": type(self.archive).__name__,
                "history": self.history.name if self.history else None,
                "graph": self.graph_up,
                "jev": jev is not None,
                "ticket_matcher": self.matcher.name,
                "retrieval": self.retriever.index.name if self.retriever else None,
                "reranker": self.retriever.reranker_name if self.retriever else None,
                "conversations": type(self.conversation_store).__name__,
                "compaction_model": self.compaction_agent.llm is not None,
            },
        )
        return self

    def _reranker(self) -> Reranker:
        k = self.cfg.knowledge
        lexical = LexicalReranker(k.lexical_min_score)
        if k.reranker == "lexical":
            return lexical
        return CrossEncoderReranker(
            self.cfg.rerank_model, doc_floor=k.rerank_min_score, incident_floor=k.rerank_incident_min_score,
            fallback=lexical,
        )  # fmt: skip

    async def _index(self, knowledge: KnowledgeBase) -> KnowledgeIndex:
        """Neo4j (the ingested knowledge) when configured and reachable, else the local runbooks + incident memory."""
        cfg, k = self.cfg, self.cfg.knowledge
        local = LocalKnowledgeIndex(
            knowledge if isinstance(knowledge, LocalKnowledgeBase) else LocalKnowledgeBase([]),
            self.incidents if isinstance(self.incidents, LocalIncidentMemory) else None,
            default_levels=k.default_access_levels,
            incident_level=k.incident_access_level,
        )
        if k.retrieval != "neo4j" or cfg.neo4j_password is None or not gemini_available(cfg):
            why = "retrieval=local" if k.retrieval != "neo4j" else "no NEO4J_PASSWORD or no Gemini for query vectors"
            log.info("knowledge retrieval: local index", extra={"why": why})
            return local
        if self.graph is None or not self.graph_up:
            log.error("Neo4j unavailable: knowledge retrieval falls back to the local index")
            return local
        index = Neo4jKnowledgeIndex(self.graph, GeminiEmbedder(cfg), overfetch=k.overfetch)
        log.info(
            "knowledge retrieval: neo4j", extra={"uri": k.neo4j_uri, "embedding_model": cfg.gemini_embedding_model}
        )
        return index

    async def _retriever(self, knowledge: KnowledgeBase) -> KnowledgeRetriever | None:
        if self.retriever_override is not _UNSET:
            return self.retriever_override
        retriever = KnowledgeRetriever(
            await self._index(knowledge), self._reranker(), KnowledgeAccess.from_dir(self.cfg.policy_dir),
            self.cfg.knowledge,
        )  # fmt: skip
        await retriever.warm()  # cross-encoder weights into memory now, never on a search's critical path
        return retriever

    def _knowledge(self) -> KnowledgeIngestion | None:
        """The learning loop's link to the knowledge ingestion service (HTTP), unless switched off or overridden."""
        if self.knowledge_ingestion_override is not _UNSET:
            return self.knowledge_ingestion_override
        if not self.cfg.knowledge.ingest_on_close:
            return None
        client = KnowledgeIngestClient(self.cfg)
        self._closers.append(client.aclose)
        return client

    def _spawn(self, coro, name: str) -> None:
        self._tasks.append(asyncio.create_task(coro, name=name))

    async def __aexit__(self, *exc) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self.waiters.cancel_all()
        await self.controller.drain()
        await self.triage.drain()
        for close in reversed(self._closers):
            with contextlib.suppress(Exception):
                await close()

    # ------------------------------------------------------------------ work
    async def ingest(self, event: LogEvent) -> list[SignalOutcome]:
        signals = self.engine.ingest(event)  # sync: a few ms on a full window
        # Yield after every event: a health poll (~80 samples) or a log batch would otherwise hold the event loop
        # for ~0.3 s+ and /healthz times out under a fault's log burst (GKE restarted the backend, 2026-12-26).
        await asyncio.sleep(0)
        return [await self.controller.on_detection(s) for s in signals]

    async def ingest_health(self, sample: HealthSample) -> None:
        await self.ingest(health_to_event(sample))

    async def tick(self) -> list[SignalOutcome]:
        return [await self.controller.on_detection(s) for s in self.engine.tick()]

    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(self.cfg.detector.tick_s)
            try:
                await self.tick()
            except Exception:  # noqa: BLE001
                log.exception("detector tick failed")

    async def _relay_changes(self) -> None:
        """State changes (from any backend instance, via Redis pub/sub) -> WS /events refetch hints."""
        async for change in self.store.changes():
            kind = "summary" if change.section == "meeting_summary" else "incident"  # summary: SRE review queue
            self.bus.publish(ConsoleEvent(type=kind, incident_id=change.incident_id, ts=change.ts))
