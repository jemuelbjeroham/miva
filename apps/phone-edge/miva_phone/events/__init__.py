"""The events publisher: the phone's state as CloudEvents (miva_contracts.events).

D-Bus signals ──wake──▶ watcher ──snapshot──▶ tracker (diff) ──▶ publisher ──▶ live stream (SSE, direct events)
desk commands ──────────────────────────────────────────────────▶ publisher ──▶ Kafka outbox (every event)
"""

from .intents import CallRegistry, Intents
from .publisher import DirectStream, EventPublisher, KafkaOutbox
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
    "Snapshot",
]
