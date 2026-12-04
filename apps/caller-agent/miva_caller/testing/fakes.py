"""Test doubles for the caller agent. Settings never read .env here: a test must not find the real Twilio keys."""

from __future__ import annotations

import asyncio

from miva_config import Settings
from miva_config.config import CallerSettings
from miva_contracts.caller import PhoneCall

from ..directory import Entry, PhoneDirectory


class FakeReporter:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str]] = []  # (call_id, call state, message)

    async def report(self, call: PhoneCall, message: str) -> None:
        self.events.append((call.call_id, call.state, message))

    async def aclose(self) -> None:
        return None

    @property
    def messages(self) -> list[str]:
        return [m for _, _, m in self.events]


def caller_cfg(**kw) -> CallerSettings:
    return CallerSettings(**{"status_poll_s": 0.001, "dedupe_s": 900, **kw})


def offline_settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[call-arg]


def directory(*people: tuple[str, str, str], caller_id: str | None = "+15550100000") -> PhoneDirectory:
    return PhoneDirectory(caller_id, {e: Entry(e, n, p) for e, n, p in people})


LENA = ("lena@example.com", "Lena", "+15550100001")
ASHA = ("asha@example.com", "Asha", "+15550100002")


async def until_done(desk, call_id: str, timeout_s: float = 3.0) -> PhoneCall:
    async def wait() -> PhoneCall:
        while True:
            c = desk.get(call_id)
            if c is not None and c.done:
                return c
            await asyncio.sleep(0.005)

    return await asyncio.wait_for(wait(), timeout_s)
