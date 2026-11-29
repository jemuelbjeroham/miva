"""Polls the simulated estate's health (`GET {simulator_url}/health` -> list[HealthSample]) and feeds it to the
detector as events. Logs arrive pushed (`POST /ingest`); health is pulled, so a silent system is still noticed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import httpx
from miva_contracts import HealthSample
from miva_observability import get_logger
from pydantic import TypeAdapter

log = get_logger(__name__)
_SAMPLES = TypeAdapter(list[HealthSample])


class HealthPoller:
    def __init__(
        self,
        url: str,
        on_sample: Callable[[HealthSample], Awaitable[None]],
        interval_s: float = 5.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.url, self.on_sample, self.interval_s = url.rstrip("/") + "/health", on_sample, interval_s
        self.http = client or httpx.AsyncClient(timeout=5.0)
        self.failures = 0

    async def poll_once(self) -> int:
        try:
            r = await self.http.get(self.url)
            r.raise_for_status()
            samples = _SAMPLES.validate_python(r.json())
        except (httpx.HTTPError, ValueError) as e:
            self.failures += 1
            if self.failures in (1, 10) or self.failures % 100 == 0:
                log.warning("health poll failed", extra={"url": self.url, "failures": self.failures, "error": str(e)})
            return 0
        self.failures = 0
        for s in samples:
            await self.on_sample(s)
        return len(samples)

    async def run(self) -> None:
        while True:
            await self.poll_once()
            await asyncio.sleep(self.interval_s)

    async def aclose(self) -> None:
        await self.http.aclose()
