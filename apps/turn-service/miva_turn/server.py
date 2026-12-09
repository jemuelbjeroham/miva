"""miva-turn's socket: `WS /turn` (bearer PHONE_AUDIO_TOKEN, checked before accept). One socket per call: binary in
= the caller (16 kHz mono s16le, any frame size); text out = `TurnEvent` JSON. Inference runs off the event loop.
GET /healthz: up, models loaded, how many calls."""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Callable

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from miva_config import Settings
from miva_contracts.call_audio import TURN_PATH

from .detector import TurnDetector

log = logging.getLogger(__name__)


def create_app(
    cfg: Settings, detector: Callable[[], TurnDetector], *, ready: Callable[[], bool] = lambda: True
) -> FastAPI:
    token = cfg.phone_audio_token.get_secret_value() if cfg.phone_audio_token else ""
    app = FastAPI(title="miva-turn (caller turn-taking)")
    app.state.calls = 0

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": ready(), "calls": app.state.calls}

    @app.websocket(TURN_PATH)
    async def turn(ws: WebSocket) -> None:
        if not token or not secrets.compare_digest(ws.headers.get("authorization", ""), f"Bearer {token}"):
            await ws.close(code=1008)
            return
        await ws.accept()
        d = detector()
        app.state.calls += 1
        events = 0
        try:
            while True:
                pcm = await ws.receive_bytes()
                for ev in await asyncio.to_thread(d.feed, pcm):
                    await ws.send_text(ev.model_dump_json(exclude_none=True))
                    events += 1
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            app.state.calls -= 1
            log.info("turn stream closed", extra={"audio_s": round(d.t_ms / 1000, 1), "events": events})

    return app
