"""Phone simulator: a fake call to miva-wss from your browser's mic and speakers (compose profile `sim`, :8075).

The page (index.html) streams your mic as 16 kHz PCM over `WS /talk`; this relay opens a call socket to miva-wss
(`phone_audio.sim_target`, bearer PHONE_AUDIO_TOKEN) exactly as the phone edge does, with `simulated: true`, so the
caller agent never touches the real phone (end_call stays local). "Phone line" squeezes your voice through 8 kHz first,
as a real call would. MIVA's voice (24 kHz) and its control frames (ready / flush / end) come back to the page.
Outgoing calls: the page's message becomes the call's brief (POST /phone/briefs on miva-wss) before the call opens.

Test aids: "Play cue" sends a cue recording (phone_audio.cues_dir) into the call instead of the mic; a DTMF tone
detector listens to MIVA's side and reports each key MIVA pressed (and how long after the cue started). "Tap" listens
in on any live call, real or simulated (both sides, listen only), through miva-wss's tap.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
import wave
from pathlib import Path

import httpx
import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from miva_config import Settings
from miva_contracts.call_audio import (
    CALL_AUDIO_PATH,
    LIVE_CALLS_PATH,
    CallAudioEnd,
    CallAudioHello,
    CallBrief,
    LiveCalls,
    listen_path,
)
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from ..dtmf import ToneDetector

log = logging.getLogger(__name__)
PAGE = Path(__file__).with_name("index.html")
HANDSET = "handset"  # the page: the owner picks up on the phone (MIVA leaves, the call goes on)
CUE = "cue:"  # the page: play this cue recording into the call (cue:<file>)


def phone_line(pcm: bytes) -> bytes:
    """16 kHz -> 8 kHz -> 16 kHz: what a narrowband call does to a voice."""
    a = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    if len(a) < 4:
        return pcm
    narrow = a[::2]
    return np.interp(np.arange(len(a)) / 2, np.arange(len(narrow)), narrow).astype("<i2").tobytes()


def wav_pcm(path: Path) -> bytes:
    """A cue recording's samples (16 kHz mono 16-bit WAV, as miva-wss's cues use)."""
    with wave.open(str(path)) as w:
        return w.readframes(w.getnframes())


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

    @app.get("/cues")
    def cues() -> dict:
        """The cue recordings this simulator can play into a call (phone_audio.cues_dir, local)."""
        d = pa.cues_dir
        return {"cues": sorted(f.name for f in d.glob("*.wav")) if d.is_dir() else []}

    @app.get("/live")
    async def live() -> dict:
        async with httpx.AsyncClient(base_url=pa.sim_target, headers=headers, timeout=5) as c:
            r = await c.get(LIVE_CALLS_PATH)
            r.raise_for_status()
        return LiveCalls.model_validate(r.json()).model_dump(mode="json")

    @app.websocket("/tap")
    async def tap(ws: WebSocket, session: str) -> None:
        """Listen in on a call (both sides), relayed from miva-wss. Listen only: nothing goes back."""
        await ws.accept()
        url = pa.sim_target.replace("http", "ws", 1) + listen_path(session)
        try:
            async with connect(url, additional_headers=headers, max_size=1 << 20) as miva:

                async def down() -> None:
                    async for m in miva:
                        await (ws.send_bytes(m) if isinstance(m, bytes) else ws.send_text(m))

                async def page_gone() -> None:
                    while (await ws.receive())["type"] != "websocket.disconnect":
                        pass  # listen only: what the page sends is ignored

                tasks = [asyncio.create_task(down()), asyncio.create_task(page_gone())]
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in tasks:
                    t.cancel()
        except (OSError, WebSocketDisconnect, InvalidStatus) as e:
            log.warning("tap failed", extra={"error": type(e).__name__})
            with contextlib.suppress(Exception):
                await ws.send_text('{"type": "note", "text": "that call is not live any more"}')
        finally:
            with contextlib.suppress(Exception):
                await ws.close()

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
        url = pa.sim_target.replace("http", "ws", 1) + CALL_AUDIO_PATH
        narrow = line == "phone"
        tones = ToneDetector(pa.out_rate)  # the far end's ear: did MIVA press a key?
        cue: dict = {"task": None, "started": None}
        handset = False
        try:
            async with connect(url, additional_headers=headers, max_size=1 << 20) as miva:
                await miva.send(hello.model_dump_json())
                send = phone_line if narrow else (lambda b: b)

                async def play_cue(name: str) -> None:
                    """The cue recording goes into the call in real time, instead of the mic, through the line."""
                    path = pa.cues_dir / Path(name).name
                    try:
                        pcm = await asyncio.to_thread(wav_pcm, path)
                    except (OSError, wave.Error):
                        await ws.send_text(f'{{"type": "note", "text": "no such cue: {Path(name).name}"}}')
                        return
                    step = pa.in_rate * pa.frame_ms // 1000 * 2
                    cue["started"] = time.monotonic()
                    await ws.send_text('{"type": "cue", "state": "playing"}')
                    for i in range(0, len(pcm), step):
                        await miva.send(send(pcm[i : i + step].ljust(step, b"\0")))
                        await asyncio.sleep(pa.frame_ms / 1000)
                    await ws.send_text('{"type": "cue", "state": "done"}')

                async def up() -> str:
                    while True:
                        msg = await ws.receive()
                        if msg["type"] == "websocket.disconnect":
                            return "hung up"
                        if (data := msg.get("bytes")) is not None:
                            if cue["task"] is None or cue["task"].done():  # the mic is off while the cue plays
                                await miva.send(send(data))
                        elif (text := msg.get("text")) == HANDSET:  # the owner picks up on the phone
                            return "handset"
                        elif text and text.startswith(CUE):
                            if cue["task"] is None or cue["task"].done():
                                cue["task"] = asyncio.create_task(play_cue(text[len(CUE) :]))

                async def down() -> None:
                    async for m in miva:
                        if isinstance(m, bytes):
                            await ws.send_bytes(m)
                            for key in tones.feed(m):
                                after = round((time.monotonic() - cue["started"]) * 1000) if cue["started"] else None
                                await ws.send_text(json.dumps({"type": "dtmf", "key": key, "after_cue_ms": after}))
                        else:
                            await ws.send_text(m)

                tasks = [asyncio.create_task(up()), asyncio.create_task(down())]
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in [*tasks, cue["task"]]:
                    if t is not None:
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
