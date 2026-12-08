"""The relay's Kafka producer (aiokafka): idempotent, acks=all, one record per outbox line, unchanged.

CloudEvents Kafka binding, structured mode: the value is the CloudEvent as JSON, the `content-type` header is
application/cloudevents+json, the key is the call_id (or the subject), so one call's events stay in order on one
partition. The outbox offset rides along as the `miva-outbox-offset` header (for tracing a record back).
"""

from __future__ import annotations

import asyncio

from aiokafka import AIOKafkaProducer
from miva_contracts.events import KafkaRecord


class AiokafkaProducer:
    def __init__(self, bootstrap: str, client_id: str = "miva-edge", request_timeout_ms: int = 15_000) -> None:
        self.bootstrap, self.client_id, self.request_timeout_ms = bootstrap, client_id, request_timeout_ms
        self._p: AIOKafkaProducer | None = None

    async def start(self) -> None:
        self._p = AIOKafkaProducer(
            bootstrap_servers=self.bootstrap,
            client_id=self.client_id,
            acks="all",
            enable_idempotence=True,
            linger_ms=5,
            request_timeout_ms=self.request_timeout_ms,
        )
        try:
            await self._p.start()
        except BaseException:
            await self.stop()
            raise

    async def send(self, records: list[KafkaRecord]) -> None:
        assert self._p is not None, "start() first"
        futures = []
        for r in records:
            headers = [(k, v.encode()) for k, v in r.headers.items()] + [("miva-outbox-offset", str(r.offset).encode())]
            futures.append(
                await self._p.send(
                    r.topic,
                    value=r.value.model_dump_json().encode(),
                    key=r.key.encode(),
                    headers=headers,
                    timestamp_ms=r.timestamp_ms,
                )
            )
        await asyncio.gather(*futures)

    async def stop(self) -> None:
        p, self._p = self._p, None
        if p is not None:
            await p.stop()
