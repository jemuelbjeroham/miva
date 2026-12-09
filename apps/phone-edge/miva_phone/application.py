"""Composition root for miva_phone: the ONLY place concrete classes are chosen.

    async with PhoneApplication() as app:   # observability, D-Bus (system: BlueZ, session: PipeWire + obexd), desk
        await app.desk.status()

Tests pass fakes (miva_phone/testing) for telephony, bluetooth and phonebook; nothing touches D-Bus then.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from types import TracebackType

from dbus_fast import BusType
from miva_config import Settings, settings
from miva_contracts.events import TOPIC_CALL_EVENTS
from miva_observability import Observability, get_logger

from .contacts import ContactBook
from .dbus import Dbus
from .desk import PhoneDesk
from .events import (
    CallRegistry,
    CallTracker,
    DirectStream,
    EventPublisher,
    EventWatcher,
    Intents,
    KafkaOutbox,
    KafkaRelay,
    RecordProducer,
)
from .interfaces import Bluetooth, Phonebook, Telephony

log = get_logger(__name__)


class PhoneApplication:
    def __init__(
        self,
        cfg: Settings | None = None,
        *,
        telephony: Telephony | None = None,
        bluetooth: Bluetooth | None = None,
        phonebook: Phonebook | None = None,
        observability: bool = True,
        producer: Callable[[], RecordProducer] | None = None,
    ) -> None:
        self.cfg = cfg or settings()
        self._tel, self._bt, self._pb = telephony, bluetooth, phonebook
        self._obs_enabled = observability
        self.obs: Observability | None = None
        self._buses: list[Dbus] = []
        self._session: Dbus | None = None
        self._system: Dbus | None = None
        self._producer = producer
        self._tasks: list[asyncio.Task] = []
        self.relay: KafkaRelay | None = None

    async def __aenter__(self) -> PhoneApplication:
        if self.cfg.phone_edge_token is None:
            raise RuntimeError("PHONE_EDGE_TOKEN is not set in .env: miva_phone will not start without it")
        self.obs = Observability("phone-edge", self.cfg).start() if self._obs_enabled else None
        pe = self.cfg.phone_edge
        tel, bt, pb = self._tel, self._bt, self._pb
        if tel is None or pb is None:
            session = await Dbus.connect(BusType.SESSION, pe.dbus_timeout_s)
            self._buses.append(session)
            self._session = session
            if tel is None:
                from .telephony import PipeWireTelephony

                tel = PipeWireTelephony(session, pe.dial_wait_s)
            if pb is None:
                from .phonebook import ObexPhonebook

                pb = ObexPhonebook(session, pe.pbap_timeout_s)
        if bt is None:
            from .bluetooth import BluezBluetooth

            system = await Dbus.connect(BusType.SYSTEM, pe.dbus_timeout_s)
            self._buses.append(system)
            self._system = system
            bt = BluezBluetooth(system, pe.phone_name, pe.connect_wait_s)
        book = ContactBook(pe.data_dir / "contacts.json").load()

        # events: tracker (diff) -> publisher -> live stream + Kafka outbox
        self.intents, self.registry = Intents(), CallRegistry()
        self.direct = DirectStream(pe.events_replay, pe.events_subscriber_queue)
        self.outbox = KafkaOutbox(pe.data_dir / "outbox", pe.outbox_max_bytes, pe.outbox_keep)
        self.publisher = EventPublisher(self.direct, self.outbox)
        tracker = CallTracker(self.intents, self.registry, book.name_of)
        self.watcher = EventWatcher(tel, bt, tracker, self.publisher, poll_s=pe.events_poll_s)
        self.desk = PhoneDesk(tel, bt, pb, book, pe, events=self.publisher, intents=self.intents,
                              registry=self.registry)  # fmt: skip
        if pe.events_enabled:
            await self._subscribe_signals()
            self._tasks.append(asyncio.create_task(self.watcher.run(), name="event-watcher"))
            if pe.kafka_bootstrap or self._producer is not None:
                self.relay = KafkaRelay(self.outbox, self._producer or self._kafka_producer, [TOPIC_CALL_EVENTS],
                                        pe.data_dir / "outbox" / "relay.json", batch=pe.relay_batch,
                                        pending_max=pe.relay_pending_max,
                                        backoff_max_s=pe.relay_backoff_max_s)  # fmt: skip
                self.outbox.on_append(self.relay.offer)
                self._tasks.append(asyncio.create_task(self.relay.run(), name="kafka-relay"))
        if pe.contacts_refresh_every_s > 0:
            self._tasks.append(asyncio.create_task(self._refresh_contacts(pe.contacts_refresh_every_s),
                                                   name="contacts-refresh"))  # fmt: skip
        log.info("miva_phone ready", extra={"port": pe.port, "contacts_cached": len(book.contacts),
                                            "events": pe.events_enabled,
                                            "kafka": pe.kafka_bootstrap if self.relay else None})  # fmt: skip
        return self

    def _kafka_producer(self) -> RecordProducer:
        from .events.kafka import AiokafkaProducer

        k, pe = self.cfg.kafka, self.cfg.phone_edge
        return AiokafkaProducer(pe.kafka_bootstrap or k.bootstrap_servers, "miva-edge", k.request_timeout_ms)

    async def _subscribe_signals(self) -> None:
        """D-Bus changes wake the watcher at once (it also polls every events_poll_s)."""
        if self._session is not None:
            await self._session.subscribe("type='signal',sender='org.pipewire.Telephony'", self.watcher.wake)
        if self._system is not None:
            await self._system.subscribe(
                "type='signal',sender='org.bluez',interface='org.freedesktop.DBus.Properties',"
                "member='PropertiesChanged',arg0='org.bluez.Device1'",
                self.watcher.wake,
            )

    async def _refresh_contacts(self, every_s: float, sleep=asyncio.sleep) -> None:
        """Keep the contacts cache fresh: pull the phonebook every `every_s` (first one after `every_s`; never while a
        call is up: the phone's Bluetooth is busy enough then)."""
        while True:
            await sleep(every_s)
            try:
                if any(c.state != "disconnected" for c in await self.desk.calls()):
                    log.info("contacts refresh skipped: a call is up")
                    continue
                await self.desk.refresh_contacts()
            except Exception as e:  # noqa: BLE001 - the phone may be away; the cache stays as it was
                log.warning(
                    "contacts refresh failed: the cache stays", extra={"error": f"{type(e).__name__}: {str(e)[:120]}"}
                )

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for bus in self._buses:
            bus.disconnect()
        if self.obs is not None:
            self.obs.stop()
