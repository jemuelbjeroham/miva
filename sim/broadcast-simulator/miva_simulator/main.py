"""Simulated broadcast estate (NOT MIVA). Tiny for now: four channels, A/B sides, six faults.

- Emits a round of logs every SIM_EMIT_INTERVAL_S (default 2 s) to the backend's POST /ingest/batch.
- GET /health: health samples (the backend polls it).
- POST /faults/{fault}?channel=CH-04 injects a fault; DELETE /faults[?channel=] clears.
- GET /pods[?channel=&system=]: simulated pods and their status; POST /pods/restart?channel=&system= restarts
  that system's pods on the channel (clears its domain's faults).
Env: BACKEND_URL (default http://localhost:8000), SIM_EMIT=0 to stop emitting.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException
from miva_contracts import HealthSample

from .faults import Estate, FaultType

log = logging.getLogger("miva_simulator")
estate = Estate()


async def emit_forever(backend_url: str, interval_s: float) -> None:
    log.info("emitting logs", extra={"backend_url": backend_url, "interval_s": interval_s})
    failures = 0
    async with httpx.AsyncClient(timeout=5) as http:
        while True:
            batch = [e.model_dump(mode="json") for e in estate.readings()]
            try:
                r = await http.post(f"{backend_url}/ingest/batch", json=batch)
                r.raise_for_status()
                if failures:
                    log.info("backend reachable again", extra={"after_failures": failures})
                failures = 0
            except httpx.HTTPError as e:
                failures += 1
                if failures in (1, 10) or failures % 100 == 0:
                    log.warning(
                        "could not send logs to the backend", extra={"failures": failures, "error": repr(e)[:200]}
                    )
            await asyncio.sleep(interval_s)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    logging.basicConfig(
        level=os.environ.get("SIM_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    task = None
    if os.environ.get("SIM_EMIT", "1") != "0":
        url = os.environ.get("BACKEND_URL", "http://localhost:8000").rstrip("/")
        task = asyncio.create_task(emit_forever(url, float(os.environ.get("SIM_EMIT_INTERVAL_S", "2"))))
    yield
    if task:
        task.cancel()


app = FastAPI(title="MIVA simulator", lifespan=lifespan)


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.get("/health")
def health() -> list[HealthSample]:
    return estate.health()


@app.post("/faults/{fault}")
def inject_fault(fault: FaultType, channel: str = "CH-04") -> dict:
    try:
        out = estate.inject(fault, channel)
        log.info("fault injected", extra={"fault": fault.value, "channel": channel})
        return out
    except KeyError:
        raise HTTPException(404, f"unknown channel {channel}") from None


@app.delete("/faults")
def clear_faults(channel: str | None = None) -> dict:
    estate.clear(channel)
    log.info("faults cleared", extra={"channel": channel or "all"})
    return {"cleared": channel or "all"}


@app.get("/faults")
def active_faults() -> dict:
    return {ch: sorted(f) for ch, f in estate.faults.items() if f}


@app.get("/pods")
def pods(channel: str | None = None, system: str | None = None) -> list[dict]:
    return estate.pods(channel, system)


@app.post("/pods/restart")
def restart_pods(channel: str, system: str) -> dict:
    try:
        out = estate.restart(channel, system)
    except KeyError:
        raise HTTPException(404, f"unknown channel {channel}") from None
    except ValueError:
        raise HTTPException(422, f"unknown system {system}") from None
    log.info("pods restarted", extra={"channel": channel, "system": system, "cleared": len(out["cleared_faults"])})
    return out
