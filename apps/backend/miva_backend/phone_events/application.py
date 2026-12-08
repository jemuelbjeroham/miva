"""Composition root of the phone events listener process: the ONLY place its concrete classes are chosen.

    async with ListenerApplication() as app:   # Redis store, the lanes that are configured, the listener running
        app.listener.stats

Tests pass a store and lanes (fakes); nothing reaches Redis, the edge or Kafka then.
"""

from __future__ import annotations

import asyncio
from types import TracebackType

import redis.asyncio as aioredis
from miva_config import Settings, settings
from miva_contracts.events import TOPIC_CALL_EVENTS
from miva_observability import get_logger

from .lanes import AiokafkaConsumer, DirectLane, KafkaLane, Lane
from .listener import PhoneListener
from .store import PhoneEventStore, RedisPhoneEventStore
from .topics import ensure_topics

log = get_logger(__name__)


class ListenerApplication:
    def __init__(
        self, cfg: Settings | None = None, *, store: PhoneEventStore | None = None, lanes: list[Lane] | None = None
    ) -> None:
        self.cfg = cfg or settings()
        self._store, self._lanes = store, lanes
        self._redis = None

    async def __aenter__(self) -> ListenerApplication:
        cfg, pl = self.cfg, self.cfg.phone_listener
        store = self._store
        if store is None:  # Redis is the hand-off to the backend: without it there is nothing to run for
            self._redis = aioredis.from_url(cfg.state.redis_url, decode_responses=True)
            await asyncio.wait_for(self._redis.ping(), 5)
            store = RedisPhoneEventStore(self._redis, prefix=cfg.state.key_prefix, keep=pl.keep)
        self.store = store
        lanes = self._lanes if self._lanes is not None else self._build_lanes(store)
        self.listener = PhoneListener(store, lanes, dedup_ttl_s=pl.dedup_ttl_s, gap_grace_s=pl.gap_grace_s,
                                      heartbeat_s=pl.heartbeat_s)  # fmt: skip
        await self.listener.start()
        log.info("phone listener running", extra={"lanes": [lane.name for lane in lanes]})
        return self

    def _build_lanes(self, store: PhoneEventStore) -> list[Lane]:
        cfg, pl = self.cfg, self.cfg.phone_listener
        lanes: list[Lane] = []
        if pl.direct_enabled:
            if cfg.phone_edge_token is None:
                log.warning("direct lane off: PHONE_EDGE_TOKEN is not set")
            else:
                lanes.append(DirectLane(cfg.phone_edge_url, cfg.phone_edge_token.get_secret_value(),
                                        last_id=store.get_last_direct_id, save_last_id=store.set_last_direct_id,
                                        read_timeout_s=cfg.phone_edge.events_keepalive_s * 3,
                                        backoff_max_s=pl.reconnect_max_s))  # fmt: skip
        if pl.kafka_enabled:
            k = cfg.kafka
            lanes.append(KafkaLane(lambda: AiokafkaConsumer(k.bootstrap_servers, TOPIC_CALL_EVENTS, pl.consumer_group,
                                                            "miva-phone-listener", k.request_timeout_ms),
                                   prepare=(lambda: ensure_topics(k)) if k.create_topics else None,
                                   backoff_max_s=pl.reconnect_max_s))  # fmt: skip
        return lanes

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.listener.stop()
        if self._redis is not None:
            await self._redis.aclose()
