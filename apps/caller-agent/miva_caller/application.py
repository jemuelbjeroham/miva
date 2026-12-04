"""Composition root for the caller agent: the ONLY place concrete classes are chosen.

    async with CallerApplication() as app:     # observability, phone directory, telephony, backend reporter, desk
        result = await app.desk.request(PhoneCallRequest(...))

Telephony: Twilio when `caller.provider = "twilio"` and TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN are in .env, else
simulated (logged, nothing rings).
"""

from __future__ import annotations

from types import TracebackType

from miva_config import Settings, settings
from miva_observability import Observability, get_logger

from .desk import CallDesk
from .directory import PhoneDirectory
from .reporting import CallReporter, HttpCallReporter
from .telephony.interfaces import Telephony
from .telephony.simulated import SimulatedTelephony

log = get_logger(__name__)


def build_telephony(cfg: Settings) -> Telephony:
    if cfg.caller.provider == "twilio":
        if cfg.twilio_account_sid and cfg.twilio_auth_token:
            from .telephony.twilio import TwilioTelephony

            return TwilioTelephony(cfg)
        log.warning("caller.provider is twilio but TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN are missing: simulated")
    return SimulatedTelephony()


class CallerApplication:
    def __init__(
        self,
        cfg: Settings | None = None,
        *,
        telephony: Telephony | None = None,
        directory: PhoneDirectory | None = None,
        reporter: CallReporter | None = None,
        observability: bool = True,
    ) -> None:
        self.cfg = cfg or settings()
        self._telephony, self._directory, self._reporter = telephony, directory, reporter
        self._obs_enabled = observability
        self.obs: Observability | None = None

    async def __aenter__(self) -> CallerApplication:
        self.obs = Observability("caller-agent", self.cfg).start() if self._obs_enabled else None
        self.directory = self._directory or PhoneDirectory.load(self.cfg.caller.directory_file)
        self.telephony = self._telephony or build_telephony(self.cfg)
        self.reporter = self._reporter or HttpCallReporter(self.cfg)
        self.desk = CallDesk(self.telephony, self.directory, self.reporter, self.cfg.caller)
        log.info(
            "caller agent ready",
            extra={"telephony": self.telephony.name, "keypad": self.desk.keypad, "people": len(self.directory.people)},
        )
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.desk.aclose()
        await self.reporter.aclose()
        await self.telephony.aclose()
        if self.obs is not None:
            self.obs.stop()
