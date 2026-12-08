"""Fakes for miva_phone tests: a phone that connects, dials and serves a phonebook, with no D-Bus.
All names and numbers are fictional."""

from __future__ import annotations

from miva_contracts.phone import PhoneCall

from ..interfaces import PhoneDevice

PHONEBOOK_VCF = """BEGIN:VCARD
VERSION:3.0
FN:Asha Rao
TEL;TYPE=CELL:+91 98450 01234
TEL;TYPE=WORK:080 4000 1234
END:VCARD
BEGIN:VCARD
VERSION:2.1
N;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:Menon;Ravi;;;
TEL;CELL:9845002345
END:VCARD
BEGIN:VCARD
VERSION:3.0
FN:Ravi Kumar
TEL;TYPE=CELL:+919845003456
END:VCARD
BEGIN:VCARD
VERSION:3.0
FN:Lena Fischer
TEL;TYPE=CELL:+49 1512 3456789
END:VCARD
BEGIN:VCARD
VERSION:3.0
FN:Bank Helpline
TEL:1800 123 4567
END:VCARD
BEGIN:VCARD
VERSION:3.0
FN:No Number
END:VCARD
"""

MISSED_VCF = """BEGIN:VCARD
VERSION:3.0
FN:Asha Rao
TEL:+919845001234
X-IRMC-CALL-DATETIME;MISSED:20261208T091500
END:VCARD
BEGIN:VCARD
VERSION:3.0
FN:
TEL:+919845009999
X-IRMC-CALL-DATETIME;TYPE=MISSED:20261208T101000
END:VCARD
"""

DIALED_VCF = """BEGIN:VCARD
VERSION:3.0
FN:Ravi Kumar
TEL:+919845003456
X-IRMC-CALL-DATETIME;DIALED:20261207T180000
END:VCARD
BEGIN:VCARD
VERSION:3.0
FN:Bank Helpline
TEL:18001234567
X-IRMC-CALL-DATETIME;DIALED:20261208T080000
END:VCARD
"""


class FakeTelephony:
    def __init__(self, connected: bool = True, appears: bool = True, refuse: Exception | None = None) -> None:
        self.connected, self.appears, self.refuse = connected, appears, refuse
        self.dialled: list[str] = []
        self.live: list[PhoneCall] = []
        self.hangups = 0
        self.actions: list[str] = []
        self.link = "idle"  # the SCO audio link state

    async def gateway(self) -> str | None:
        return "/org/pipewire/Telephony/ag1" if self.connected else None

    async def audio_link(self) -> str | None:
        return (await self.transport())[0]

    async def transport(self) -> tuple[str | None, int | None]:
        return (self.link, 1) if self.connected else (None, None)

    async def calls(self) -> list[PhoneCall]:
        return list(self.live)

    async def dial(self, number: str) -> PhoneCall | None:
        if self.refuse:
            raise self.refuse
        self.dialled.append(number)
        call = PhoneCall(id=f"call{len(self.dialled)}", number=number, state="dialing")
        if self.appears:
            self.live.append(call)
            return call
        return None

    def ring(self, number: str = "+919845001234", state: str = "incoming") -> PhoneCall:
        """A call comes in (state incoming, or waiting while another call is up)."""
        call = PhoneCall(id=f"call{len(self.live) + len(self.dialled) + 10}", number=number, state=state, incoming=True)
        self.live.append(call)
        return call

    def _set(self, call_id: str, **update) -> None:
        self.live = [c.model_copy(update=update) if c.id == call_id else c for c in self.live]

    async def answer(self, call_id: str) -> None:
        self.actions.append(f"answer {call_id}")
        self._set(call_id, state="active")

    async def hangup(self, call_id: str) -> None:
        self.actions.append(f"hangup {call_id}")
        self.live = [c for c in self.live if c.id != call_id]

    async def hangup_all(self) -> None:
        self.hangups += 1
        self.actions.append("hangup_all")
        self.live = []

    async def hold_and_answer(self) -> None:
        self.actions.append("hold_and_answer")
        self.live = [c.model_copy(update={"state": {"active": "held", "waiting": "active"}.get(c.state, c.state)})
                     for c in self.live]  # fmt: skip

    async def send_tones(self, tones: str) -> None:
        self.actions.append(f"tones {tones}")

    async def swap(self) -> None:
        if self.refuse:
            raise self.refuse
        self.actions.append("swap")
        self.live = [c.model_copy(update={"state": {"active": "held", "held": "active"}.get(c.state, c.state)})
                     for c in self.live]  # fmt: skip


class FakeBluetooth:
    def __init__(self, paired: bool = True, connected: bool = True, telephony: FakeTelephony | None = None) -> None:
        self.paired, self.connected, self.tel = paired, connected, telephony
        self.actions: list[str] = []

    async def adapter_powered(self) -> bool:
        return True

    async def phone(self) -> PhoneDevice | None:
        if not self.paired:
            return None
        return PhoneDevice("/org/bluez/hci0/dev_00_00_00_00_00_01", "00:00:00:00:00:01", "Test Phone", self.connected)

    async def connect(self, phone: PhoneDevice) -> None:
        self.actions.append("connect")
        self.connected = True
        if self.tel:
            self.tel.connected = True

    async def disconnect(self, phone: PhoneDevice) -> None:
        self.actions.append("disconnect")
        self.connected = False
        if self.tel:
            self.tel.connected = False


class FakePhonebook:
    def __init__(self, books: dict[str, str] | None = None, error: Exception | None = None) -> None:
        self.books = books if books is not None else {"pb": PHONEBOOK_VCF, "mch": MISSED_VCF, "och": DIALED_VCF}
        self.error = error
        self.pulls: list[tuple[str, int | None]] = []

    async def pull(self, address: str, book: str, max_count: int | None = None) -> str:
        self.pulls.append((book, max_count))
        if self.error:
            raise self.error
        return self.books.get(book, "")


class FakeProducer:
    """The relay's Kafka producer, in memory: `sent` holds what Kafka acknowledged. `down` makes start() fail;
    `fail_after` makes the next send fail after that many records were acknowledged (a half-sent batch)."""

    def __init__(self, sent: list | None = None) -> None:
        self.sent: list = [] if sent is None else sent
        self.down = False
        self.fail_after: int | None = None
        self.started = 0

    async def start(self) -> None:
        if self.down:
            raise ConnectionError("kafka unreachable")
        self.started += 1

    async def send(self, records: list) -> None:
        if self.fail_after is not None:
            n, self.fail_after = self.fail_after, None
            self.sent.extend(records[:n])
            raise ConnectionError("broker went away mid-batch")
        self.sent.extend(records)

    async def stop(self) -> None:
        return None
