"""Composition root for the MIVA voice agent. This is the ONLY place where concrete classes are chosen and
wired together; every feature module depends on Protocols and receives its collaborators here.

    async with VoiceAgentApplication() as app:          # __aenter__: observability, pools, directory, ports
        session = await app.join(JoinRequest(meet_url=...))
        ...
        await app.leave()

Parallelism: each meeting runs ~12 independent asyncio workers (audio fan-out, VAD + transcription,
active-speaker + roster + track-activity diarization feeders, keyframe capture + tagging, wake detection,
Live response pump, timers) under a Supervisor; CPU-bound work (pHash, JPEG) runs in a thread pool.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from types import TracebackType

from miva_config import Settings, settings
from miva_contracts import JoinRequest, MeetingStatus, Speaker, Utterance
from miva_contracts.incident import BridgeRoster
from miva_observability import Observability, bind_context
from playwright.async_api import Page

from .audio.ring_buffer import RollingAudioBuffer
from .audio.vad import EnergyVad, VadSegmenter
from .console.chat import ChatTransport, ConsoleChatSession
from .console.chat_model import ChatModel, chat_model_for
from .console.context import ConsoleBackend, HttpConsoleBackend
from .console.conversations import ConversationBackend, HttpConversations
from .console.session import ConsoleTransport, ConsoleVoiceSession
from .console.state import Console, ConsoleSessions
from .console.tools import RawToolbox
from .conversation.context import (
    ContextAssembler,
    HttpIncidentBriefs,
    IncidentBriefs,
    IncidentSource,
    KeyframeSource,
    RosterSource,
    TranscriptSource,
)
from .conversation.controller import ConversationController
from .conversation.responder import GeminiLiveResponder, Responder
from .conversation.state import ConversationStateMachine
from .conversation.tools import CompositeToolbox, McpToolbox, NoTools, Toolbox
from .conversation.wake import WakeWordDetector
from .core.bus import EventBus
from .core.clock import Clock, SystemClock
from .core.topics import ACTIVE_SPEAKERS, AUDIO_MIX, AUDIO_TRACK, KEYFRAME, PARTIAL, ROSTER, UTTERANCE
from .diarization.attributor import SpeakerAttributor
from .diarization.directory import PeopleDirectory
from .diarization.feeders import TrackActivityMonitor, feed_active_speakers, feed_roster
from .diarization.identity import IdentityResolver
from .diarization.roster import RosterState
from .diarization.timeline import IntervalTimeline
from .keyframes.capture import KeyframeCapture
from .keyframes.detector import ChangeDetector
from .keyframes.redactor import NoopRedactor, Redactor
from .keyframes.screen_reader import GeminiScreenReader, ScreenReader
from .keyframes.sources import FrameSource, PageCanvasSource
from .keyframes.store import KeyframeStore
from .keyframes.tagger import KeyframeTagger
from .meet.actions import MeetingActions
from .meet.admit import AdmitWatcher
from .meet.audio import PageAudioBridge, PulseAudioBridge
from .meet.audio.base import AudioBridge
from .meet.browser import BrowserSession
from .meet.chat import MeetChat
from .meet.controls import MeetControls
from .meet.dom_watcher import MeetDomWatcher
from .meet.join import JoinFlow, validate_meet_url
from .meet.roster_report import report_roster
from .meet.selectors import PROFILES, SelectorProfile
from .reporting import HttpMeetingReporter, MeetingReporter, build_transcript
from .session import MeetingSession, PageParts, SessionParts, new_session_id
from .transcript.ledger import JsonlSink, TranscriptLedger
from .transcript.pipeline import TranscriptionPipeline
from .transcription.base import StreamingTranscriber
from .transcription.gemini_live import GeminiLiveTranscriber

log = logging.getLogger(__name__)


@dataclass
class Ports:
    """External adapters. Defaults talk to Gemini; tests and evals swap in fakes."""

    transcriber: StreamingTranscriber
    responder: Responder
    redactor: Redactor
    frame_source: Callable[[Page, SelectorProfile, Clock], FrameSource] = PageCanvasSource
    screen_reader: ScreenReader | None = None  # None: Gemini (only called when someone shares the screen to chat)
    toolbox: Callable[[Settings, str], Toolbox] | None = None  # None: the MCP server at cfg.mcp_url
    reporter: MeetingReporter | None = None  # None: POST the transcript to the backend (learning loop)
    console_backend: ConsoleBackend | None = None  # None: GET {backend_url}/operator/voice-context
    console_toolbox: Callable[[Settings, str, str], RawToolbox] | None = None  # (cfg, agent, scope); None: MCP
    chat_model: ChatModel | None = None  # console chat; None: config `models.chat` (primary + fallback)
    conversations: ConversationBackend | None = None  # None: the backend's /conversations
    briefs: IncidentBriefs | None = None  # None: the backend's /incidents/{id}/brief (MIVA on a bridge)

    @classmethod
    def gemini(cls, cfg: Settings) -> Ports:
        return cls(
            GeminiLiveTranscriber(cfg), GeminiLiveResponder(cfg), NoopRedactor(), screen_reader=GeminiScreenReader(cfg)
        )


class VoiceAgentApplication:
    def __init__(
        self,
        cfg: Settings | None = None,
        *,
        ports: Ports | None = None,
        clock: Clock | None = None,
        observability: bool = True,
        browser_factory: Callable[[Settings], BrowserSession] | None = None,
        bridge_factory: Callable[[Settings, EventBus, Clock], AudioBridge] | None = None,
    ) -> None:
        self.cfg = cfg or settings()
        self._ports, self._clock, self._obs_enabled = ports, clock, observability
        self._browser_factory = browser_factory or (lambda c: BrowserSession(c.meet))
        self._bridge_factory = bridge_factory or _default_bridge
        self.session: MeetingSession | None = None

    # ---- lifecycle --------------------------------------------------------------------------------------
    async def __aenter__(self) -> VoiceAgentApplication:
        self.obs = Observability("voice-agent", self.cfg).start() if self._obs_enabled else None
        self.clock = self._clock or SystemClock()
        self.ports = self._ports or Ports.gemini(self.cfg)
        self.reporter: MeetingReporter = self.ports.reporter or HttpMeetingReporter(self.cfg)
        self.briefs: IncidentBriefs | None = self.ports.briefs  # built on the first bridge with an incident
        self.executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="miva-cpu")
        self.directory = PeopleDirectory.from_file(self.cfg.policy_dir / "people.yaml")
        self.selectors = PROFILES[self.cfg.meet.selector_profile]
        self.console_backend: ConsoleBackend = self.ports.console_backend or HttpConsoleBackend(self.cfg)
        self.consoles = ConsoleSessions(
            self._console_toolbox, self.console_backend, ttl_s=self.cfg.operator.session_ttl_s
        )
        self.conversations: ConversationBackend = self.ports.conversations or HttpConversations(self.cfg)
        self.chat_model: ChatModel = self.ports.chat_model or chat_model_for(self.cfg)
        log.info("voice agent ready", extra={"selectors": self.selectors.name, "audio": self.cfg.meet.audio_backend})
        return self

    def _console_toolbox(self, agent: str, scope: str) -> RawToolbox:
        cfg = self.cfg
        if not cfg.conversation.tools_enabled:
            return NoTools()
        if self.ports.console_toolbox is not None:
            return self.ports.console_toolbox(cfg, agent, scope)
        main = McpToolbox(cfg.mcp_agent_url(agent), scope, timeout_s=cfg.tools.live_tool_timeout_s)
        if agent == "sre":  # the SRE console also calls through the phone (miva-phone-mcp: dial, hang up, contacts)
            phone = McpToolbox(cfg.phone_mcp_agent_url(agent), scope, timeout_s=cfg.tools.live_tool_timeout_s)
            return CompositeToolbox(main, phone)
        return main

    async def console(
        self, session_id: str, console: Console, seat: str, transport: ConsoleTransport, *, principal=None
    ) -> None:
        """One push-to-talk connection from the operator or SRE console (WS /voice/{session})."""
        state = await self.consoles.get(session_id, console, seat, principal=principal)
        with bind_context(session_id=session_id[:24], console=console):
            await ConsoleVoiceSession(
                state,
                transport,
                self.ports.responder,
                self.console_backend,
                vad=EnergyVad(self.cfg.audio.vad_threshold_dbfs),
                idle_close_s=self.cfg.conversation.transcriber_idle_close_s,
            ).run()

    async def chat(
        self, conversation_id: str | None, console: Console, seat: str, transport: ChatTransport, *, principal=None
    ) -> None:
        """One console chat connection (WS /chat/{conversation_id}); None starts a new conversation."""
        key = f"chat:{conversation_id or 'new-' + uuid.uuid4().hex[:12]}"
        state = await self.consoles.get(key, console, seat, principal=principal)

        def opened(cid: str) -> None:
            if key != f"chat:{cid}":
                self.consoles.rekey(key, f"chat:{cid}")

        with bind_context(session_id=key[:24], console=console):
            await ConsoleChatSession(
                state,
                transport,
                self.chat_model,
                self.console_backend,
                self.conversations,
                conversation_id,
                reply_timeout_s=self.cfg.chat.reply_timeout_s,
                partial_every_s=self.cfg.chat.partial_every_s,
                on_open=opened,
            ).run()

    def _briefs(self) -> IncidentBriefs:
        if self.briefs is None:
            self.briefs = HttpIncidentBriefs(self.cfg)
        return self.briefs

    async def __aexit__(
        self, et: type[BaseException] | None, e: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.leave()
        await self.consoles.aclose()
        await self.console_backend.aclose()
        await self.conversations.aclose()
        aclose = getattr(self.reporter, "aclose", None)
        if aclose is not None:
            await aclose()
        aclose = getattr(self.briefs, "aclose", None)
        if aclose is not None:
            await aclose()
        self.executor.shutdown(wait=False, cancel_futures=True)
        if self.obs:
            self.obs.stop()

    # ---- use cases ----------------------------------------------------------------------------------------
    async def join(self, req: JoinRequest) -> MeetingSession:
        if self.session and self.session.active:
            raise RuntimeError(f"already in a meeting ({self.session.session_id}); leave first")
        validate_meet_url(req.meet_url, self.selectors)
        self.session = self.build_session(req)
        with bind_context(incident_id=req.incident_id):
            await self.session.start()
        return self.session

    async def leave(self) -> None:
        if self.session:
            s, self.session = self.session, None
            await s.stop()
            await self._report(s)

    async def _page_closed(self, s: MeetingSession) -> None:
        """Meet closed under the session: leave it (stop the workers, report the call) if it is still ours."""
        if self.session is s:
            await self.leave()

    async def _report(self, s: MeetingSession) -> None:
        """The call is over for MIVA: the backend summarizes it for the incident (only calls tied to one)."""
        if not s.incident_id:
            log.info("call had no incident: transcript not reported", extra={"session_id": s.session_id})
            return
        with bind_context(incident_id=s.incident_id, session_id=s.session_id):
            try:  # the consoles stop showing the bridge as live
                await self.reporter.bridge_roster(
                    BridgeRoster(incident_id=s.incident_id, session_id=s.session_id, ended=True)
                )
            except Exception:  # noqa: BLE001 - leaving must always succeed
                log.warning("roster end not sent", exc_info=True)
            t = build_transcript(
                s.p.ledger.all(), incident_id=s.incident_id, session_id=s.session_id, meet_url=s.meet_url
            )
            try:
                await self.reporter.meeting_ended(t)
            except Exception:  # noqa: BLE001 - leaving must always succeed; the JSONL transcript is on disk
                log.warning("transcript report failed", exc_info=True)

    def status(self) -> MeetingStatus:
        return self.session.status() if self.session else MeetingStatus(active=False)

    # ---- wiring -------------------------------------------------------------------------------------------
    def build_session(self, req: JoinRequest) -> MeetingSession:
        cfg, clock, bus = self.cfg, self.clock, EventBus()
        session_id = new_session_id()
        a, k, cv = cfg.audio, cfg.keyframes, cfg.conversation

        # diarization state
        speakers_tl, tracks_tl, roster = IntervalTimeline(), IntervalTimeline(), RosterState()
        resolver = IdentityResolver(self.directory, meeting_domain_restricted=req.domain_restricted)
        per_track = cfg.meet.audio_backend == "page"
        attributor = SpeakerAttributor(speakers_tl, roster, resolver, tracks=tracks_tl if per_track else None)

        # transcript
        ledger = TranscriptLedger(bus, sinks=[JsonlSink(cv.transcript_dir / f"{session_id}.jsonl")])
        vad = EnergyVad(a.vad_threshold_dbfs)
        segmenter = VadSegmenter(
            vad,
            sample_rate=a.sample_rate,
            frame_ms=a.frame_ms,
            min_speech_ms=a.vad_min_speech_ms,
            hangover_ms=a.vad_hangover_ms,
            split_after_ms=a.vad_split_after_ms,
            max_segment_ms=a.vad_max_segment_ms,
        )
        pipeline = TranscriptionPipeline(
            audio=bus.subscribe(AUDIO_MIX, 1024),
            segmenter=segmenter,
            transcriber=self.ports.transcriber,
            attributor=attributor,
            ledger=ledger,
            bus=bus,
            clock=clock,
            session_id=session_id,
            incident_id=req.incident_id,
            idle_close_s=cv.transcriber_idle_close_s,
        )

        # keyframes
        store = KeyframeStore(k.store_dir, session_id, jpeg_quality=k.jpeg_quality, retention_hours=k.retention_hours)
        tagger = KeyframeTagger(bus.subscribe(UTTERANCE), store)

        # conversation
        buffer = RollingAudioBuffer(a.ring_buffer_s, a.sample_rate)
        state = ConversationStateMachine(clock, cv.engaged_window_s)
        sources: list = [
            TranscriptSource(ledger, cv.recent_transcript_s),
            KeyframeSource(store, self.ports.redactor, k.send_latest_n),
            RosterSource(roster),
        ]
        incident_source: IncidentSource | None = None
        if req.incident_id:  # the live incident: plan, executor progress, approvals waiting
            incident_source = IncidentSource(self._briefs(), req.incident_id, refresh_s=cv.brief_refresh_s)
            incident_source.warm()  # read it now: the first "MIVA, why this call?" must already have it
            sources.append(incident_source)
        assembler = ContextAssembler(sources, budget_ms=cv.context_budget_ms)
        bridge = self._bridge_factory(cfg, bus, clock)
        tool_scope = req.incident_id or session_id  # what every tool call is filed under (MCP audit + limits)
        if not cv.tools_enabled:
            toolbox: Toolbox = NoTools()
        elif self.ports.toolbox is not None:
            toolbox = self.ports.toolbox(cfg, tool_scope)
        else:
            toolbox = McpToolbox(cfg.mcp_agent_url("meeting"), tool_scope, timeout_s=cfg.tools.live_tool_timeout_s)

        def _on_reply(text: str, start: datetime, end: datetime, interrupted: bool) -> None:
            ledger.append(
                Utterance(
                    ts=start,
                    end_ts=end,
                    speaker=Speaker.miva(),
                    text=text + (" [interrupted]" if interrupted else ""),
                    source="miva",
                    session_id=session_id,
                    incident_id=req.incident_id,
                )
            )

        controller = ConversationController(
            partials=bus.subscribe(PARTIAL),
            utterances=bus.subscribe(UTTERANCE),
            audio=bus.subscribe(AUDIO_MIX, 1024),
            buffer=buffer,
            wake=WakeWordDetector(cv.wake_words),
            state=state,
            assembler=assembler,
            responder=self.ports.responder,
            audio_out=bridge,
            clock=clock,
            output_rate=a.output_sample_rate,
            pre_wake_s=cv.pre_wake_audio_s,
            on_stop=_on_stop,
            on_reply=_on_reply,
            toolbox=toolbox,
            keyframes=bus.subscribe(KEYFRAME, 64),
            load_keyframe=lambda ref: store.load_for_export(ref, self.ports.redactor),
            incident_updates=incident_source.changes() if incident_source else None,
        )

        speakers_sub, roster_sub = bus.subscribe(ACTIVE_SPEAKERS, 512), bus.subscribe(ROSTER)
        report_sub = bus.subscribe(ROSTER, 64) if req.incident_id else None

        workers = {
            "transcription": pipeline.run,
            "diarization.speakers": lambda: feed_active_speakers(speakers_sub, speakers_tl),
            "diarization.roster": lambda: feed_roster(roster_sub, roster),
            "keyframes.tagger": tagger.run,
            "conversation.audio": controller.run_audio,
            "conversation.partials": controller.run_partials,
            "conversation.utterances": controller.run_utterances,
            "conversation.timer": controller.run_timer,
            "conversation.keyframes": controller.run_keyframes,  # the screen as it changes while engaged
            "conversation.tools": toolbox.specs,  # warm-up: fetch the tool list before the first wake
        }
        if incident_source is not None:  # the brief kept fresh, and its changes told to MIVA while she is engaged
            workers["conversation.incident"] = incident_source.run
            workers["conversation.incident_updates"] = controller.run_incident_updates
        if report_sub is not None and req.incident_id:  # who is in the call -> the consoles' live bridges
            iid = req.incident_id
            workers["meet.roster_report"] = lambda: report_roster(
                report_sub, self.reporter, incident_id=iid, session_id=session_id,
                miva_state=lambda: controller.state.state.value, every_s=cfg.meet.roster_report_s,
            )  # fmt: skip
        if per_track:
            workers["diarization.tracks"] = TrackActivityMonitor(bus.subscribe(AUDIO_TRACK, 1024), tracks_tl, vad).run

        selectors, executor = self.selectors, self.executor

        async def wire_page(page: Page) -> PageParts:
            capture = KeyframeCapture(
                self.ports.frame_source(page, selectors, clock),
                ChangeDetector(
                    threshold=k.phash_threshold,
                    color_threshold=k.color_threshold,
                    fine_ratio=k.fine_change_ratio,
                    settle_frames=k.settle_frames,
                    min_interval_s=k.min_interval_s,
                ),
                store,
                bus,
                clock,
                executor,
                poll_interval_s=k.poll_interval_s,
                incident_id=req.incident_id,
            )
            watcher = MeetDomWatcher(
                page, selectors, bus, clock, poll_ms=cfg.meet.speaker_poll_ms, roster_every_s=cfg.meet.roster_poll_s
            )
            page_workers = {"meet.dom": watcher.run, "keyframes.capture": capture.run}
            if cfg.meet.auto_admit:
                page_workers["meet.admit"] = AdmitWatcher(page, selectors, poll_s=cfg.meet.auto_admit_poll_s).run
            chat = MeetChat(page, selectors)
            actions = MeetingActions(
                chat,
                MeetControls(page, selectors),
                store,
                self.ports.redactor,
                self.ports.screen_reader or GeminiScreenReader(cfg),
            )
            return PageParts(JoinFlow(page, selectors, cfg.meet.join_timeout_s), page_workers, chat, actions)

        parts = SessionParts(
            bus=bus,
            browser=self._browser_factory(cfg),
            bridge=bridge,
            ledger=ledger,
            keyframes=store,
            controller=controller,
            workers=workers,
            wire_page=wire_page,
        )
        return MeetingSession(
            parts, meet_url=req.meet_url, incident_id=req.incident_id, session_id=session_id,
            on_page_closed=self._page_closed,
        )  # fmt: skip


def _default_bridge(cfg: Settings, bus: EventBus, clock: Clock) -> AudioBridge:
    if cfg.meet.audio_backend == "pulse":
        return PulseAudioBridge(bus, clock, sample_rate=cfg.audio.sample_rate)
    return PageAudioBridge(bus, cfg.audio.sample_rate)


async def _on_stop() -> None:
    # TODO(backend): POST backend /incidents/{id}/cancel so pending actions are cancelled too
    log.info("spoken stop: pending actions should be cancelled (backend hook not wired yet)")
