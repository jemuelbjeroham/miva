"""The two lanes the listener hears the phone on. Each runs until cancelled, reconnecting with backoff, and reports
its status (connecting / live / down) as it changes.

- DirectLane: the edge's live stream (miva_phone GET /events, SSE, bearer PHONE_EDGE_TOKEN). Low latency, direct
  events only. It resumes after a reconnect with Last-Event-ID; the edge replays what was missed.
- KafkaLane: the `miva.call-events` topic (consumer group, offsets committed after each batch is recorded).
  Every event, a little later; it is also what fills the gaps the live stream leaves.

Both hand each CloudEvent to `on_event`; the listener decides whether it is new. Event content is never logged
(it carries phone numbers).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Protocol

import httpx
from miva_contracts.console import LaneStatus
from miva_contracts.events import CloudEvent
from miva_observability import get_logger
from pydantic import ValidationError

log = get_logger(__name__)

OnEvent = Callable[[CloudEvent], Awaitable[None]]
OnStatus = Callable[[LaneStatus], None]
Sleep = Callable[[float], Awaitable[None]]


class Lane(Protocol):
    name: str

    async def run(self, on_event: OnEvent, on_status: OnStatus) -> None: ...


class _Backoff:
    def __init__(self, max_s: float, sleep: Sleep) -> None:
        self.max_s, self.sleep, self.s = max_s, sleep, 1.0

    def reset(self) -> None:
        self.s = 1.0

    async def wait(self) -> None:
        await self.sleep(self.s)
        self.s = min(self.s * 2, self.max_s)


# ---- the edge's live stream ---------------------------------------------------------------------------------------
def parse_sse(buffer: list[str]) -> tuple[str | None, str | None]:
    """One SSE frame's lines -> (id, data). Comment lines (keepalives) and other fields are ignored."""
    ev_id, data = None, []
    for line in buffer:
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "id":
            ev_id = value
        elif field == "data":
            data.append(value)
    return ev_id, "\n".join(data) if data else None


class DirectLane:
    name = "direct"

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        last_id: Callable[[], Awaitable[str | None]],
        save_last_id: Callable[[str], Awaitable[None]],
        read_timeout_s: float = 45.0,
        backoff_max_s: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.url, self.token = base_url.rstrip("/") + "/events", token
        self.last_id, self.save_last_id = last_id, save_last_id
        self.timeout = httpx.Timeout(5.0, read=read_timeout_s)
        self.transport, self.backoff = transport, _Backoff(backoff_max_s, sleep)

    async def run(self, on_event: OnEvent, on_status: OnStatus) -> None:
        async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
            while True:
                on_status("connecting")
                try:
                    await self._stream(client, on_event, on_status)
                    log.info("live stream ended by the edge; reconnecting")
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 - the edge away or restarting: retry
                    log.warning("live stream down; retrying", extra={"error": f"{type(e).__name__}: {e}"[:200],
                                                                     "retry_s": self.backoff.s})  # fmt: skip
                on_status("down")
                await self.backoff.wait()

    async def _stream(self, client: httpx.AsyncClient, on_event: OnEvent, on_status: OnStatus) -> None:
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "text/event-stream"}
        if last := await self.last_id():
            headers["Last-Event-ID"] = last
        async with client.stream("GET", self.url, headers=headers) as resp:
            resp.raise_for_status()
            on_status("live")
            self.backoff.reset()
            log.info("live stream connected", extra={"resume": bool(last)})
            buffer: list[str] = []
            async for line in resp.aiter_lines():
                if line:
                    buffer.append(line)
                    continue
                ev_id, data = parse_sse(buffer)
                buffer = []
                if data is None:
                    continue
                try:
                    ev = CloudEvent.model_validate_json(data)
                except ValidationError:
                    log.warning("live stream frame skipped: not a CloudEvent")
                    continue
                await on_event(ev)
                await self.save_last_id(ev_id or ev.id)


# ---- Kafka --------------------------------------------------------------------------------------------------------
class Consumer(Protocol):
    async def start(self) -> None: ...
    async def getmany(self, timeout_ms: int) -> list[bytes]: ...  # the values of the records polled
    async def commit(self) -> None: ...
    async def ping(self) -> None: ...  # raises when the broker cannot be reached
    async def stop(self) -> None: ...


class KafkaLane:
    name = "kafka"

    def __init__(
        self,
        consumer: Callable[[], Consumer],
        *,
        prepare: Callable[[], Awaitable[object]] | None = None,  # before each connect (e.g. create the topics)
        ping_s: float = 5.0,
        backoff_max_s: float = 30.0,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.new_consumer, self.prepare, self.ping_s = consumer, prepare, ping_s
        self.backoff, self.sleep = _Backoff(backoff_max_s, sleep), sleep

    async def run(self, on_event: OnEvent, on_status: OnStatus) -> None:
        while True:
            on_status("connecting")
            consumer = self.new_consumer()
            try:
                if self.prepare is not None:
                    await self.prepare()
                await consumer.start()
                on_status("live")
                self.backoff.reset()
                log.info("Kafka lane connected")
                await self._consume(consumer, on_event, on_status)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - Kafka away: retry
                log.warning("Kafka lane down; retrying", extra={"error": f"{type(e).__name__}: {e}"[:200],
                                                                "retry_s": self.backoff.s})  # fmt: skip
            finally:
                with contextlib.suppress(Exception):
                    await consumer.stop()
            on_status("down")
            await self.backoff.wait()

    async def _consume(self, consumer: Consumer, on_event: OnEvent, on_status: OnStatus) -> None:
        loop = asyncio.get_running_loop()
        next_ping = loop.time() + self.ping_s
        while True:
            values = await consumer.getmany(1000)
            for value in values:
                try:
                    ev = CloudEvent.model_validate_json(value)
                except ValidationError:
                    log.warning("Kafka record skipped: not a CloudEvent")
                    continue
                await on_event(ev)
            if values:
                await consumer.commit()  # recorded (or known), so the group may move on
            if loop.time() >= next_ping:  # the consumer does not raise when the broker goes; ask it
                await asyncio.wait_for(consumer.ping(), self.ping_s)
                on_status("live")
                next_ping = loop.time() + self.ping_s


class AiokafkaConsumer:
    """The Kafka lane's consumer (aiokafka): a consumer group from the earliest offset, manual commits."""

    def __init__(self, bootstrap: str, topic: str, group: str, client_id: str, request_timeout_ms: int) -> None:
        from aiokafka import AIOKafkaConsumer

        self._c = AIOKafkaConsumer(
            topic,
            bootstrap_servers=bootstrap,
            group_id=group,
            client_id=client_id,
            enable_auto_commit=False,
            auto_offset_reset="earliest",
            request_timeout_ms=request_timeout_ms,
        )

    async def start(self) -> None:
        await self._c.start()

    async def getmany(self, timeout_ms: int) -> list[bytes]:
        batches = await self._c.getmany(timeout_ms=timeout_ms)
        return [m.value for msgs in batches.values() for m in msgs if m.value is not None]

    async def commit(self) -> None:
        await self._c.commit()

    async def ping(self) -> None:
        await self._c.topics()  # a metadata request: fails when the broker is gone

    async def stop(self) -> None:
        await self._c.stop()
