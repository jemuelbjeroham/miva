"""Composition root for miva_phone: the ONLY place concrete classes are chosen.

    async with PhoneApplication() as app:   # observability, D-Bus (system: BlueZ, session: PipeWire + obexd), desk
        await app.desk.status()

Tests pass fakes (miva_phone/testing) for telephony, bluetooth and phonebook; nothing touches D-Bus then.
"""

from __future__ import annotations

from types import TracebackType

from dbus_fast import BusType
from miva_config import Settings, settings
from miva_observability import Observability, get_logger

from .contacts import ContactBook
from .dbus import Dbus
from .desk import PhoneDesk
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
    ) -> None:
        self.cfg = cfg or settings()
        self._tel, self._bt, self._pb = telephony, bluetooth, phonebook
        self._obs_enabled = observability
        self.obs: Observability | None = None
        self._buses: list[Dbus] = []

    async def __aenter__(self) -> PhoneApplication:
        if self.cfg.phone_edge_token is None:
            raise RuntimeError("PHONE_EDGE_TOKEN is not set in .env: miva_phone will not start without it")
        self.obs = Observability("phone-edge", self.cfg).start() if self._obs_enabled else None
        pe = self.cfg.phone_edge
        tel, bt, pb = self._tel, self._bt, self._pb
        if tel is None or pb is None:
            session = await Dbus.connect(BusType.SESSION, pe.dbus_timeout_s)
            self._buses.append(session)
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
            bt = BluezBluetooth(system, pe.phone_name, pe.connect_wait_s)
        book = ContactBook(pe.data_dir / "contacts.json").load()
        self.desk = PhoneDesk(tel, bt, pb, book, pe)
        log.info("miva_phone ready", extra={"port": pe.port, "contacts_cached": len(book.contacts)})
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        for bus in self._buses:
            bus.disconnect()
        if self.obs is not None:
            self.obs.stop()
