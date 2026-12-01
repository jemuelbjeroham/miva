"""Simulated broadcast estate (NOT MIVA): 6 channels with A/B paths, a satellite link, a studio, real low-res
picture + sound per source, probes that measure it, and chaos scenarios to break it.

Estate / multiviewer (the backend's multiviewer adapter reads these; the browser plays the HLS directly):
- GET  /multiviewer                       -> MultiviewerSnapshot: every source (alarms, meters, stream_url) + layouts
- WS   /multiviewer/stream                -> {"type": "sources", "sources": [...]} every tick
- GET  /live/{source}/index.m3u8          -> the source's picture + sound (HLS, ~4 s behind)
- GET  /inventory/topology                -> Topology: channels, paths, components, probes (the CMDB stand-in)
- GET  /health                            -> HealthSample per component (the backend polls it)
- GET  /status                            -> EstateStatus: faults, what is on air, renderers
Logs: a round of component logs every SIM_EMIT_INTERVAL_S (2 s) to the backend's POST /ingest/batch.

Breaking and fixing it:
- GET  /chaos                             -> the chaos panel (buttons) for demos
- GET  /chaos/scenarios                   -> ChaosScenario list
- POST /chaos/{name}?channel=&side=       -> ChaosResult (inject that scenario's fault)
- POST /faults                            <- FaultRequest (any fault, any component)
- POST /faults/{legacy}?channel=          <- the earlier catalogue (asset_truncated_side_b, source_feed_loss, ...)
- GET  /faults · DELETE /faults[?channel=] · DELETE /faults/{id}
- GET  /pods[?channel=&system=]           -> ComponentStatus list (the pod tools)
- POST /pods/restart?channel=&system=[&side=]  -> RestartResult (clears that component's faults: the fix)
- POST /control/changeover?channel=&side= -> ChangeoverResult (put side A or B on air)

Env: BACKEND_URL (http://localhost:8000), SIM_EMIT=0 (no logs), SIM_MEDIA=0 (no ffmpeg: measurements are
modelled), SIM_PUBLIC_URL (base for stream URLs, default http://localhost:8001), SIM_TICK_S (1).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from miva_contracts import HealthSample, LogEvent
from miva_contracts.estate import (
    ChangeoverResult,
    ChaosResult,
    ChaosScenario,
    ComponentStatus,
    EstateStatus,
    Fault,
    FaultRequest,
    MultiviewerSnapshot,
    RestartResult,
    Topology,
)

from . import estate as estate_mod
from .chaos import SCENARIOS
from .engine import Simulator
from .faults import FaultError

log = logging.getLogger("miva_simulator")
LIVE = estate_mod.MEDIA / ".live"
PANEL = Path(__file__).resolve().parent / "static" / "chaos.html"


def _flag(name: str, default: str = "1") -> bool:
    return os.environ.get(name, default) not in ("0", "false", "no")


class _LogPush:
    def __init__(self, backend_url: str) -> None:
        self.url = backend_url.rstrip("/") + "/ingest/batch"
        self.http = httpx.AsyncClient(timeout=5)
        self.failures = 0

    async def __call__(self, batch: list[LogEvent]) -> None:
        try:
            r = await self.http.post(self.url, json=[e.model_dump(mode="json") for e in batch])
            r.raise_for_status()
            if self.failures:
                log.info("backend reachable again", extra={"after_failures": self.failures})
            self.failures = 0
        except httpx.HTTPError as e:
            self.failures += 1
            if self.failures in (1, 10) or self.failures % 100 == 0:
                log.warning(
                    "could not send logs to the backend", extra={"failures": self.failures, "error": repr(e)[:200]}
                )


def build_sim() -> Simulator:
    media = _flag("SIM_MEDIA") and shutil.which("ffmpeg") is not None
    est = estate_mod.load()
    if media and not est.library_built:
        log.warning("media library not built (make sim-media): running without picture")
    return Simulator(
        est,
        media=media,
        live_dir=LIVE,
        stream_base=os.environ.get("SIM_PUBLIC_URL", "http://localhost:8001"),
    )


sim = build_sim()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    logging.basicConfig(
        level=os.environ.get("SIM_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per log push every 2 s is noise
    LIVE.mkdir(parents=True, exist_ok=True)
    await sim.start()
    push = _LogPush(os.environ.get("BACKEND_URL", "http://localhost:8000")) if _flag("SIM_EMIT") else None
    task = asyncio.create_task(
        sim.run(float(os.environ.get("SIM_TICK_S", "1")), push, float(os.environ.get("SIM_EMIT_INTERVAL_S", "2"))),
        name="estate-tick",
    )
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await sim.stop()


app = FastAPI(title="MIVA simulator", lifespan=lifespan)
# The consoles play the HLS straight from here (cross-origin): read-only, simulated content.
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"], allow_headers=["*"])
LIVE.mkdir(parents=True, exist_ok=True)
app.mount("/live", StaticFiles(directory=LIVE), name="live")


def _bad(e: Exception) -> HTTPException:
    return HTTPException(404 if isinstance(e, KeyError) else 422, str(e).strip("'"))


# ------------------------------------------------------------------ estate
@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.get("/health")
def health() -> list[HealthSample]:
    return sim.health()


@app.get("/status")
def status() -> EstateStatus:
    return sim.status()


@app.get("/multiviewer")
def multiviewer() -> MultiviewerSnapshot:
    return sim.snapshot()


@app.websocket("/multiviewer/stream")
async def multiviewer_stream(ws: WebSocket) -> None:
    await ws.accept()
    q: asyncio.Queue = asyncio.Queue(maxsize=2)
    sim.subscribers.add(q)
    try:
        await ws.send_json({"type": "sources", "sources": [s.model_dump(mode="json") for s in sim.snapshot().sources]})
        while True:
            await ws.send_json(await q.get())
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        sim.subscribers.discard(q)


@app.get("/inventory/topology")
def topology() -> Topology:
    return sim.topology()


# ------------------------------------------------------------------ chaos + faults
@app.get("/chaos", response_class=HTMLResponse)
def chaos_panel() -> str:
    return PANEL.read_text()


@app.get("/chaos/scenarios")
def chaos_scenarios() -> list[ChaosScenario]:
    return list(SCENARIOS.values())


@app.post("/chaos/{name}")
def chaos(name: str, channel: str | None = None, side: str | None = None) -> ChaosResult:
    s = SCENARIOS.get(name)
    if s is None:
        raise HTTPException(404, f"unknown scenario {name}")
    target_side = s.side if side is None else (None if side == "both" else side)
    try:
        faults = sim.inject(
            FaultRequest(
                kind=s.kind, channel=channel or s.channel, side=target_side, params=s.params, note=f"chaos {name}"
            )
        )
    except (FaultError, ValueError) as e:
        raise _bad(e) from None
    log.info("chaos", extra={"scenario": name, "faults": [f.id for f in faults]})
    return ChaosResult(scenario=name, faults=faults)


@app.post("/faults")
def inject(req: FaultRequest) -> list[Fault]:
    try:
        return sim.inject(req)
    except FaultError as e:
        raise _bad(e) from None


@app.post("/faults/{legacy}")
def inject_legacy(legacy: str, channel: str = "CH-04") -> dict:
    try:
        faults = sim.faults.inject_legacy(legacy, channel)
    except FaultError as e:
        raise HTTPException(404, str(e)) from None
    for f in faults:
        sim._onset_event(f)
    return {"injected": legacy, "channel": channel, "faults": [f.model_dump(mode="json") for f in faults]}


@app.get("/faults")
def active_faults() -> list[Fault]:
    return list(sim.faults.active.values())


@app.delete("/faults")
def clear_faults(channel: str | None = None) -> dict:
    gone = sim.clear(channel)
    return {"cleared": [f.id for f in gone], "channel": channel or "all"}


@app.delete("/faults/{fault_id}")
def clear_fault(fault_id: str) -> Fault:
    f = sim.faults.remove(fault_id)
    if f is None:
        raise HTTPException(404, f"no active fault {fault_id}")
    return f


# ------------------------------------------------------------------ fixing it
@app.get("/pods")
def pods(channel: str | None = None, system: str | None = None) -> list[ComponentStatus]:
    return sim.components(channel, system)


@app.post("/pods/restart")
def restart_pods(channel: str, system: str, side: str | None = None) -> RestartResult:
    try:
        return sim.restart(channel, system, side)
    except FaultError as e:
        raise _bad(e) from None


@app.post("/control/changeover")
def changeover(channel: str, side: str) -> ChangeoverResult:
    if side not in ("A", "B"):
        raise HTTPException(422, "side is A or B")
    try:
        return sim.changeover(channel, side)
    except KeyError as e:
        raise _bad(e) from None
