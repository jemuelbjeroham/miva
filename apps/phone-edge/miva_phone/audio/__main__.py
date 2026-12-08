"""Run the call audio client: python -m miva_phone.audio (systemd miva-phone-audio on the phone edge VM).

Composition root: the edge's call events (this VM's miva_phone) -> one stream per connected call -> miva-wss.
"""

from __future__ import annotations

import asyncio
import logging

from miva_config import Settings, settings
from miva_observability import Observability

from .calls import EdgeCallEvents
from .client import CallAudioClient, CallStream, websockets_connector
from .pipes import PipeWirePipes

log = logging.getLogger("miva_phone.audio")


def build(cfg: Settings) -> CallAudioClient:
    pe, pa = cfg.phone_edge, cfg.phone_audio
    edge_token = cfg.phone_edge_token.get_secret_value() if cfg.phone_edge_token else None
    audio_token = cfg.phone_audio_token.get_secret_value() if cfg.phone_audio_token else None
    if not audio_token:
        raise RuntimeError("PHONE_AUDIO_TOKEN is not set in .env: the call audio client will not start without it")
    events = EdgeCallEvents(pe.audio_edge_url, edge_token, backoff_max_s=pe.audio_backoff_max_s)

    def stream(call):
        return CallStream(call, url=pe.audio_ws_url, token=audio_token, connect=websockets_connector,
                          pipes=lambda: PipeWirePipes(pe.audio_in_node, pe.audio_out_node, pa.in_rate, pa.out_rate),
                          in_rate=pa.in_rate, out_rate=pa.out_rate, frame_ms=pa.frame_ms,
                          backoff_max_s=pe.audio_backoff_max_s)  # fmt: skip

    return CallAudioClient(events.follow, stream)


async def main() -> None:
    cfg = settings()
    async with Observability("phone-audio", cfg):
        if not cfg.phone_edge.audio_enabled:
            log.info("call audio is off (phone_edge.audio_enabled): idle")
            await asyncio.Event().wait()
        log.info("call audio client up", extra={"miva_wss": cfg.phone_edge.audio_ws_url,
                                                "in": cfg.phone_edge.audio_in_node,
                                                "out": cfg.phone_edge.audio_out_node})  # fmt: skip
        await build(cfg).run()


if __name__ == "__main__":
    asyncio.run(main())
