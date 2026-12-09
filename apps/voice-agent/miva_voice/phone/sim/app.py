"""Phone simulator: a fake call to miva-wss from your browser's mic and speakers (compose profile `sim`, :8075).

The page (index.html) streams your mic as 16 kHz PCM over `WS /talk`; this relay opens a call socket to miva-wss
(`phone_audio.sim_target`, bearer PHONE_AUDIO_TOKEN) exactly as the phone edge does, with `simulated: true`, so the
caller agent never touches the real phone (end_call stays local). "Phone line" squeezes your voice through 8 kHz first,
as a real call would. MIVA's voice (24 kHz) and its control frames (ready / flush / end) come back to the page.
Outgoing calls: the page's message becomes the call's brief (POST /phone/briefs on miva-wss) before the call opens.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from pathlib import Path

import httpx
import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from miva_config import Settings
from miva_contracts.call_audio import CALL_AUDIO_PATH, CallAudioEnd, CallAudioHello, CallBrief

log = logging.getLogger(__name__)
PAGE = Path(__file__).with_name("index.html")
HANDSET = "handset"  # the page: the owner picks up on the phone (MIVA leaves, the call goes on)


def phone_line(pcm: bytes) -> bytes:
    """16 kHz -> 8 kHz -> 16 kHz: what a narrowband call does to a voice."""
    a = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    if len(a) < 4:
        return pcm
    narrow = a[::2]
    return np.interp(np.arange(len(a)) / 2, np.arange(len(narrow)), narrow).astype("<i2").tobytes()


def create_app(cfg: Settings) -> FastAPI:
    pa = cfg.phone_audio
    token = cfg.phone_audio_token.get_secret_value() if cfg.phone_audio_token else ""
    headers = {"Authorization": f"Bearer {token}"}
    app = FastAPI(title="MIVA phone simulator (test tool)")

    @app.get("/", response_class=HTMLResponse)
    def page() -> str:
        return PAGE.read_text()

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "target": pa.sim_target}

    @app.websocket("/talk")
    async def talk(ws: WebSocket, direction: str = "incoming", name: str = "", number: str = "+919845000099",
                   message: str = "", line: str = "phone") -> None:  # fmt: skip
        await ws.accept()
        if direction == "outgoing" and message.strip():
            brief = CallBrief(number=number, message=message.strip(), contact_name=name or None, requested_by="sim")
            async with httpx.AsyncClient(base_url=pa.sim_target, headers=headers, timeout=5) as c:
                r = await c.post("/phone/briefs", json=brief.model_dump(mode="json"))
            await ws.send_text(f'{{"type": "note", "text": "brief: {r.status_code}"}}')
        cid = f"sim-{uuid.uuid4().hex[:10]}"
        hello = CallAudioHello(call_id=cid, subject=f"call/{cid}", direction=direction,  # type: ignore[arg-type]
                               number=number or None, name=name or None, simulated=True,
                               in_rate=pa.in_rate, out_rate=pa.out_rate, frame_ms=pa.frame_ms)  # fmt: skip
        from websockets.asyncio.client import connect

        url = pa.sim_target.replace("http", "ws", 1) + CALL_AUDIO_PATH
        narrow = line == "phone"
        handset = False
        try:
            async with connect(url, additional_headers=headers, max_size=1 << 20) as miva:
                await miva.send(hello.model_dump_json())

                async def up() -> str:
                    while True:
                        msg = await ws.receive()
                        if msg["type"] == "websocket.disconnect":
                            return "hung up"
                        if (data := msg.get("bytes")) is not None:
                            await miva.send(phone_line(data) if narrow else data)
                        elif msg.get("text") == HANDSET:  # the owner picks up on the phone: MIVA's audio leaves
                            return "handset"

                async def down() -> None:
                    async for m in miva:
                        await (ws.send_bytes(m) if isinstance(m, bytes) else ws.send_text(m))

                tasks = [asyncio.create_task(up()), asyncio.create_task(down())]
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in tasks:
                    t.cancel()
                handset = tasks[0].done() and not tasks[0].cancelled() and tasks[0].result() == "handset"
                with contextlib.suppress(Exception):
                    reason = "taken on the handset" if handset else "tester hung up"
                    await miva.send(CallAudioEnd(reason=reason).model_dump_json())
            if handset:  # like the phone: the call goes on without MIVA until the tester hangs up
                await ws.send_text('{"type": "handset"}')
                while (await ws.receive())["type"] != "websocket.disconnect":
                    pass
        except (OSError, WebSocketDisconnect) as e:
            log.warning("sim call failed", extra={"error": type(e).__name__})
        finally:
            with contextlib.suppress(Exception):
                await ws.close()

    return app
