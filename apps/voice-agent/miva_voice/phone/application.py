"""miva-wss composition root: the call agent (phone_audio.agent) and the WebSocket app.

`sample` (default) needs nothing; `live` builds the Gemini Live responder (paid; switched on explicitly).
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI
from miva_config import Settings

from .agents import CallAgent, LiveCallAgent, SampleCallAgent
from .server import create_app


def agent_factory(cfg: Settings) -> Callable[[], CallAgent]:
    if cfg.phone_audio.agent == "live":
        from ..conversation.responder import GeminiLiveResponder

        responder = GeminiLiveResponder(cfg)
        return lambda: LiveCallAgent(cfg, responder)
    return lambda: SampleCallAgent(cfg)


def build_app(cfg: Settings) -> FastAPI:
    return create_app(cfg, agent_factory(cfg))
