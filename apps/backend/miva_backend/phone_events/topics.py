"""MIVA's Kafka topics, created when missing (the Kafka lane does this before it connects; idempotent).

The topic names come from the catalogue (miva_contracts.events); partitions, replication and retention from config
(KafkaSettings). The same code works against compose Kafka and a managed cluster (where topics may also be made by
Terraform: then this finds them and does nothing). Auto-creation is off in the broker, so nothing else creates them.
"""

from __future__ import annotations

from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from aiokafka.errors import TopicAlreadyExistsError
from miva_config.config import KafkaSettings
from miva_contracts.events import TOPIC_AGENT_EVENTS, TOPIC_CALL_EVENTS, TOPIC_TRANSCRIPTS
from miva_observability import get_logger

log = get_logger(__name__)

TOPICS = (TOPIC_CALL_EVENTS, TOPIC_TRANSCRIPTS, TOPIC_AGENT_EVENTS)


async def ensure_topics(k: KafkaSettings, client_id: str = "miva-topics") -> list[str]:
    """Create the topics that do not exist yet; returns the ones it created."""
    admin = AIOKafkaAdminClient(bootstrap_servers=k.bootstrap_servers, client_id=client_id,
                                request_timeout_ms=k.request_timeout_ms)  # fmt: skip
    await admin.start()
    try:
        missing = [t for t in TOPICS if t not in set(await admin.list_topics())]
        if not missing:
            return []
        config = {"retention.ms": str(k.retention_ms)}
        try:
            await admin.create_topics([NewTopic(t, k.partitions, k.replication_factor, topic_configs=config)
                                       for t in missing])  # fmt: skip
        except TopicAlreadyExistsError:  # another process made them first
            pass
        log.info("Kafka topics created", extra={"topics": missing, "partitions": k.partitions})
        return missing
    finally:
        await admin.close()
