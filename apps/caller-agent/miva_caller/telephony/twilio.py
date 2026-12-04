"""Twilio Programmable Voice over its REST API (async, httpx), authenticated with the account SID + auth token.

    place      POST /Accounts/{sid}/Calls.json        To, From, Twiml (inline: no web server needed), Timeout,
                                                      TimeLimit, StatusCallback (when MIVA has a public URL)
    fetch      GET  /Accounts/{sid}/Calls/{CallSid}.json
    hangup     POST /Accounts/{sid}/Calls/{CallSid}.json  Status=completed
    own_numbers, buy_number, verified_numbers, verify_number: the account's numbers (CLI `python -m miva_caller`)

Docs: https://www.twilio.com/docs/voice/api/call-resource and
https://www.twilio.com/docs/phone-numbers/api/incomingphonenumber-resource. A trial account can only call
verified numbers and plays a trial notice before the call's own audio.
"""

from __future__ import annotations

import httpx
from miva_config import Settings
from miva_observability import get_logger

from ..directory import mask
from .interfaces import ProviderCall, TelephonyError, state_of

log = get_logger(__name__)
STATUS_EVENTS = ("initiated", "ringing", "answered", "completed")


class TwilioTelephony:
    name = "twilio"

    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        if not (cfg.twilio_account_sid and cfg.twilio_auth_token):
            raise RuntimeError("TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN must be set in .env")
        sid = cfg.twilio_account_sid.get_secret_value()
        self._client = client or httpx.AsyncClient(
            base_url=f"{cfg.caller.twilio_api_url.rstrip('/')}/Accounts/{sid}",
            auth=(sid, cfg.twilio_auth_token.get_secret_value()),
            timeout=cfg.caller.request_timeout_s,
        )

    async def _send(self, method: str, path: str, **kw) -> dict:
        try:
            r = await self._client.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise TelephonyError(f"Twilio unreachable: {type(e).__name__}") from e
        if r.status_code >= 400:
            try:
                body = r.json()
            except ValueError:
                body = {}
            raise TelephonyError(
                str(body.get("message") or f"Twilio returned {r.status_code}"),
                code=body.get("code"),
                status=r.status_code,
            )
        return r.json()

    async def place(
        self, to: str, from_: str, twiml: str, *, status_url: str | None, ring_timeout_s: int, max_call_s: int
    ) -> ProviderCall:
        form: dict[str, str | list[str]] = {
            "To": to,
            "From": from_,
            "Twiml": twiml,
            "Timeout": str(ring_timeout_s),
            "TimeLimit": str(max_call_s),
        }
        if status_url:  # a repeated form key: one StatusCallbackEvent per event
            form |= {
                "StatusCallback": status_url,
                "StatusCallbackMethod": "POST",
                "StatusCallbackEvent": list(STATUS_EVENTS),
            }
        body = await self._send("POST", "/Calls.json", data=form)
        log.info(
            "twilio call placed", extra={"call_sid": body.get("sid"), "to": mask(to), "status": body.get("status")}
        )
        return ProviderCall(ref=body["sid"], state=state_of(body.get("status")))

    async def fetch(self, ref: str) -> ProviderCall:
        body = await self._send("GET", f"/Calls/{ref}.json")
        duration = body.get("duration")
        return ProviderCall(ref=ref, state=state_of(body.get("status")), duration_s=int(duration) if duration else None)

    async def hangup(self, ref: str) -> None:
        await self._send("POST", f"/Calls/{ref}.json", data={"Status": "completed"})

    async def own_numbers(self) -> list[str]:
        body = await self._send("GET", "/IncomingPhoneNumbers.json", params={"PageSize": 50})
        return [
            n["phone_number"]
            for n in body.get("incoming_phone_numbers", [])
            if (n.get("capabilities") or {}).get("voice", False)
        ]

    # ---------------------------------------------------------------- account setup (CLI only)
    async def buy_number(self, country: str = "US") -> str:
        """Search the first voice-capable local number in `country` and buy it (a trial account's one free number
        comes out of its trial credit). Returns the number (E.164)."""
        found = await self._send(
            "GET",
            f"/AvailablePhoneNumbers/{country.upper()}/Local.json",
            params={"VoiceEnabled": "true", "PageSize": 1},
        )
        choices = found.get("available_phone_numbers") or []
        if not choices:
            raise TelephonyError(f"no voice-capable local numbers available in {country.upper()}")
        bought = await self._send(
            "POST",
            "/IncomingPhoneNumbers.json",
            data={"PhoneNumber": choices[0]["phone_number"], "FriendlyName": "MIVA"},
        )
        log.info("twilio number bought", extra={"number": mask(bought["phone_number"])})
        return bought["phone_number"]

    async def verified_numbers(self) -> list[str]:
        body = await self._send("GET", "/OutgoingCallerIds.json", params={"PageSize": 50})
        return [n["phone_number"] for n in body.get("outgoing_caller_ids", [])]

    async def verify_number(self, number: str, name: str) -> str:
        """Start verifying a number (needed before a trial account may call it): Twilio phones it and the person
        types the returned code. Returns the validation code."""
        body = await self._send(
            "POST", "/OutgoingCallerIds/ValidationRequests.json", data={"PhoneNumber": number, "FriendlyName": name}
        )
        return str(body.get("validation_code", ""))

    async def aclose(self) -> None:
        await self._client.aclose()
