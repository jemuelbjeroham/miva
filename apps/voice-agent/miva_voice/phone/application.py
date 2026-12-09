"""miva-wss composition root: the call agent (phone_audio.agent), the call store (Redis), the reporter to the backend
and the incoming-call desk. Concrete classes are chosen only here.

`live` (default): MIVA's caller agent, with its MCP tools (agent phone_caller on miva-phone-mcp), on the voice that
phone_audio.voice names ("gemini": with miva-turn's turn-taking; "openai": OpenAI Realtime's own), falling back to
phone_audio.voice_fallback at the start of a call.
`sample`: a fixed recording, no model.
"""

from __future__ import annotations

from fastapi import FastAPI
from miva_config import Settings

from ..conversation.tools import McpToolbox
from .agents import SampleCallAgent
from .brains import BrainFactory, gemini_connector, openai_connector
from .caller import CallerAgent
from .incoming import IncomingDesk, follow_call_events
from .reporter import HttpCallReporter
from .server import PhoneDeps, create_app
from .store import RedisCallStore
from .turn_link import WsTurnLink


def build_app(cfg: Settings) -> FastAPI:
    pa = cfg.phone_audio
    store = RedisCallStore(cfg)
    reporter = HttpCallReporter(cfg)

    def toolbox(session_id: str) -> McpToolbox:
        return McpToolbox(cfg.phone_mcp_agent_url("phone_caller"), session_id, timeout_s=cfg.tools.live_tool_timeout_s)

    if pa.agent == "live":
        from ..conversation.responder import GeminiLiveResponder
        from .summary import ModelSummarizer

        token = cfg.phone_audio_token.get_secret_value() if cfg.phone_audio_token else None
        brains = BrainFactory(cfg, {
            "gemini": gemini_connector(cfg, GeminiLiveResponder(cfg), lambda: WsTurnLink.open(pa.turn_url, token)),
            "openai": openai_connector(cfg),
        })  # fmt: skip
        summarizer = ModelSummarizer(cfg)

        def agent():
            return CallerAgent(cfg, brains, store, summarizer, toolbox)
    else:

        def agent():
            return SampleCallAgent(cfg)

    deps = PhoneDeps(agent=agent, store=store, reporter=reporter, closers=[reporter.aclose, store.aclose])
    deps.background.append(reporter.run)
    if pa.auto_answer and cfg.phone_edge_token is not None:
        edge_token = cfg.phone_edge_token.get_secret_value()
        desk = IncomingDesk(lambda: follow_call_events(cfg.phone_edge_url, edge_token), toolbox,
                            answer_after_s=pa.answer_after_s)  # fmt: skip
        deps.background.append(desk.run)
    return create_app(cfg, deps)
