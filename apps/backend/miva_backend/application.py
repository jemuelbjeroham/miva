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
from miva_config import Settings, settings
from miva_contracts import HealthSample, LogEvent
from miva_contracts.console import ConsoleEvent
from miva_observability import get_logger

from .activity.feed import Activity, ActivityLog, MemoryActivityLog, RedisActivityLog
from .agents.compaction_agent import CompactionAgent, Limits
from .agents.evidence import EvidenceGatherer
from .agents.executor_agent import ExecutorAgent, ExecutorLimits
from .agents.llm import GeminiStructured, StructuredLLM, gemini_available
from .agents.meeting_manager import MeetingManager
from .agents.summarizer import Summarizer
from .agents.troubleshooting_agent import TroubleshootingAgent
from .approvals import ApprovalRelay, ApprovalWaiters, console_seat
from .classifiers.handoff import HandoffRouter
from .classifiers.jev_client import JevClient
from .classifiers.severity import SeverityClassifier
from .clients.mcp import McpToolClient, NoTools, ToolCaller, ToolCatalog
from .clients.mcp_internal import ApprovalGateway, MCPInternalClient
from .clients.voice import VoiceAgentClient
from .conversations.scheduler import CompactionScheduler
from .conversations.service import ChatPolicy, Conversations
from .conversations.store import ConversationStore, MemoryConversationStore, RedisConversationStore
from .detector.engine import DetectorEngine
from .detector.rule_editor import RuleEditor
from .detector.rules import load_rules
from .events.bus import EventBus
from .ingest.health_poller import HealthPoller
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
from .rag.store import KnowledgeBase, LocalKnowledgeBase
from .state.archive import FirestoreArchive, IncidentArchive, MemoryArchive, NullArchive
from .state.redis_store import RedisStateStore
from .state.store import MemoryStateStore, StateStore
from .tickets.desk import TicketDesk
from .tickets.gateway import TicketGateway
from .tickets.matcher import CrossEncoderMatcher, IssueMatcher, LexicalMatcher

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
        clock: Callable[[], datetime] = utcnow,
        background: bool = True,
    ) -> None:
        self.cfg = cfg or settings()
        self._overrides = dict(store=store, archive=archive, jev=jev, llms=llms, tools=tools, voice=voice)
        self.knowledge_override, self.clock, self.background = knowledge, clock, background
        self.incidents_override = incidents
        self.matcher_override = matcher
        self.approvals_override = approvals
        self.conversations_override = conversations
        self.executor_tools_override, self.activity_override = executor_tools, activity
        self.multiviewer_override = multiviewer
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

    def _archive(self) -> IncidentArchive:
        if self._overrides["archive"] is not None:
            return self._overrides["archive"]
        kind = self.cfg.state.archive
        if kind == "memory":
            return MemoryArchive()
        if kind == "firestore":
            try:
                return FirestoreArchive(self.cfg.state.firestore_collection, project=self.cfg.google_cloud_project)
            except Exception:  # noqa: BLE001 - no credentials / emulator locally
                log.warning("Firestore unavailable: incident history is not persisted")
        return NullArchive()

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
        keep = self.cfg.activity.keep
        if isinstance(self.store, RedisStateStore):  # every backend instance streams the same feed
            return RedisActivityLog(self.store.r, prefix=self.cfg.state.key_prefix, keep=keep)
        return MemoryActivityLog(keep)

    def _llm(self, role: str, model: str) -> StructuredLLM | None:
        llms = self._overrides["llms"]
        if llms is not None:
            return llms.get(role)
        return GeminiStructured(model, self.cfg, role=role) if gemini_available(self.cfg) else None

    async def __aenter__(self) -> BackendApp:
        cfg = self.cfg
        self.policy = Policy.load(cfg.policy_dir)
        self.store = await self._store()
        self._closers.append(self.store.close)
        self.archive = self._archive()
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
        classifier = SeverityClassifier(
            jev, self._llm("severity", cfg.gemini_severity_model), yes=cfg.jev_yes, no=cfg.jev_no
        )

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

        self.alerts = AlertNotifier(self.store, self.bus)
        self.meeting = MeetingManager(
            self.store,
            tools,
            self.policy,
            llm=self._llm("meeting", cfg.gemini_meeting_model),
            voice=voice,
            join_bridge=a.join_bridge,
        )
        self.incidents = self._incidents()
        gatherer = EvidenceGatherer(
            self.window,
            knowledge,
            self.incidents,
            log_lines=a.evidence_log_lines,
            knowledge_k=a.knowledge_top_k,
            past_k=a.past_incidents_top_k,
        )
        self.troubleshooting = TroubleshootingAgent(
            self.store, gatherer, known_tools(cfg), llm=self._llm("troubleshooting", cfg.gemini_troubleshooting_model)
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
            llm=self._llm("executor", cfg.gemini_executor_model),
            limits=ExecutorLimits(a.approval_wait_s, a.step_output_chars),
        )
        self.summarizer = Summarizer(
            self.store, self._llm("summarizer", cfg.gemini_summarizer_model), max_chars=a.transcript_max_chars
        )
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
            budgets=Budgets(
                a.alert_timeout_s,
                a.meeting_timeout_s,
                a.troubleshooting_timeout_s,
                a.summarizer_timeout_s,
                a.executor_timeout_s,
            ),
            executor=self.executor,
            activity=self.activity,
            execute_plans=a.execute_plans,
            max_replans=a.max_replans,
        )
        self.handoff = HandoffDesk(
            HandoffRouter(jev, yes=cfg.handoff.yes, no=cfg.handoff.no),
            self.store,
            self.controller,
            self.troubleshooting,
            self.activity,
        )
        self.rule_editor = RuleEditor(self.engine, self._llm("rule_editor", cfg.gemini_rule_editor_model))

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
            OnCallRoster.load(cfg.policy_dir),
            tools,
            dedupe_s=op.page_dedupe_s,
            clock=self.clock,
        )
        self.operator_context = OperatorContext(self.store, self.window, max_lines=op.logs_max_lines)
        # the operator console's wall: the multiviewer's sources + MIVA's incidents and logs
        self.multiviewer = self.multiviewer_override or SimulatorMultiviewer(cfg.simulator_url)
        self._closers.append(self.multiviewer.aclose)
        self.wall = OperatorWall(self.multiviewer, self.store, self.window)

        # human in the loop: console Approve / Reject -> MCP /internal/approvals (approver = the console seat)
        gateway = self.approvals_override
        if gateway is None:
            internal = MCPInternalClient(
                cfg.mcp_url, cfg.mcp_internal_token.get_secret_value() if cfg.mcp_internal_token else None
            )
            self._closers.append(internal.aclose)
            gateway = internal
        self.approval_relay = ApprovalRelay(gateway, console_seat("console:sre", op.sre_console_role), self.waiters)

        # console chat conversations: stored here, compacted by the compaction agent every 20 min and on close
        ch = cfg.chat
        self.conversation_store = self._conversation_store()
        self._closers.append(self.conversation_store.close)
        self.compaction_agent = CompactionAgent(
            self._llm("compaction", cfg.gemini_compaction_model),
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
                "jev": jev is not None,
                "ticket_matcher": self.matcher.name,
                "conversations": type(self.conversation_store).__name__,
                "compaction_model": self.compaction_agent.llm is not None,
            },
        )
        return self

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
        for close in reversed(self._closers):
            with contextlib.suppress(Exception):
                await close()

    # ------------------------------------------------------------------ work
    async def ingest(self, event: LogEvent) -> list[SignalOutcome]:
        return [await self.controller.on_signal(s) for s in self.engine.ingest(event)]

    async def ingest_health(self, sample: HealthSample) -> None:
        await self.ingest(health_to_event(sample))

    async def tick(self) -> list[SignalOutcome]:
        return [await self.controller.on_signal(s) for s in self.engine.tick()]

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
