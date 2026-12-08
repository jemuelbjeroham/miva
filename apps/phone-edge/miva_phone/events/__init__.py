"""The events publisher: the phone's state as CloudEvents (miva_contracts.events).

D-Bus signals ──wake──▶ watcher ──snapshot──▶ tracker (diff) ──▶ publisher ──▶ live stream (SSE, direct events)
desk commands ──────────────────────────────────────────────────▶ publisher ──▶ Kafka outbox (every event)
                                                                       outbox ──▶ relay ──▶ Kafka (compose, on the Mac)
"""

from .intents import CallRegistry, Intents
from .publisher import DirectStream, EventPublisher, KafkaOutbox
from .relay import KafkaRelay, RecordProducer, RelayStatus
from .tracker import CallTracker, Snapshot
from .watcher import EventWatcher

__all__ = [
    "CallRegistry",
    "CallTracker",
    "DirectStream",
    "EventPublisher",
    "EventWatcher",
    "Intents",
    "KafkaOutbox",
    "KafkaRelay",
    "RecordProducer",
    "RelayStatus",
    "Snapshot",
]
