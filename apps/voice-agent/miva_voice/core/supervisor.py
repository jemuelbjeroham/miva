"""Runs the long-lived pipeline workers in parallel. One crashing worker is logged and restarted with backoff
instead of silently killing the meeting session."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

log = logging.getLogger(__name__)

Worker = Callable[[], Awaitable[None]]


class Supervisor:
    def __init__(self, name: str, *, max_restarts: int = 5, backoff_s: float = 0.5) -> None:
        self.name, self.max_restarts, self.backoff_s = name, max_restarts, backoff_s
        self._tasks: dict[str, asyncio.Task] = {}

    def start(self, name: str, worker: Worker) -> None:
        if name in self._tasks:
            raise ValueError(f"worker '{name}' already running")
        self._tasks[name] = asyncio.create_task(self._run(name, worker), name=f"{self.name}:{name}")

    async def _run(self, name: str, worker: Worker) -> None:
        restarts = 0
        while True:
            try:
                await worker()
                return  # clean exit
            except asyncio.CancelledError:
                raise
            except Exception:
                restarts += 1
                log.exception("worker crashed", extra={"worker": name, "restarts": restarts})
                if restarts > self.max_restarts:
                    log.error("worker gave up", extra={"worker": name})
                    return
                await asyncio.sleep(self.backoff_s * 2 ** (restarts - 1))

    @property
    def running(self) -> list[str]:
        return [n for n, t in self._tasks.items() if not t.done()]

    async def stop(self) -> None:
        for t in self._tasks.values():
            t.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()
