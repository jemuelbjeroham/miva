"""`Handset` adapter: miva_phone on the Linux phone edge (apps/phone-edge, `phone_edge_url`, bearer PHONE_EDGE_TOKEN).

Every response is parsed into its `miva_contracts.phone` / `miva_contracts.events` model. An edge refusal (4xx/5xx)
becomes a RuntimeError with the edge's reason, which the dispatcher hands back to the agent as the tool's error.
Numbers are personal data: error text is scrubbed of anything that looks like one before it can reach a log.
"""

from __future__ import annotations

import re
from typing import Any, TypeVar
from urllib.parse import quote

import httpx
from miva_config import Settings
from miva_contracts.events import CloudEvent, KafkaRelayStatus
from miva_contracts.phone import (
    BluetoothState,
    CallActionResult,
    CallHistoryEntry,
    ContactList,
    ContactMatch,
    ContactsRefreshResult,
    DialResult,
    PhoneCall,
    PhoneStatus,
    mask,
)
from pydantic import TypeAdapter

T = TypeVar("T")
_NUMBER_LIKE = re.compile(r"\+?\d[\d\s\-().]{5,}\d")


def scrub(text: str) -> str:
    """'call +919845001234 failed' -> 'call +91…234 failed'."""
    return _NUMBER_LIKE.sub(lambda m: mask(m.group()), text)


def _hint(body: dict[str, Any]) -> str:
    """The edge's extras an agent can act on (which calls or contacts to choose from), without any numbers."""
    if calls := body.get("calls"):
        return " (calls: " + ", ".join(f"{c.get('id')} {c.get('state')}" for c in calls if isinstance(c, dict)) + ")"
    if contacts := body.get("contacts"):
        return " (contacts: " + ", ".join(str(c.get("name")) for c in contacts if isinstance(c, dict)) + ")"
    return ""


class EdgeHandset:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        tok = cfg.phone_edge_token.get_secret_value() if cfg.phone_edge_token else None
        self._client = client or httpx.AsyncClient(
            base_url=cfg.phone_edge_url,
            headers={"Authorization": f"Bearer {tok}"} if tok else {},
            timeout=cfg.phone_edge.client_timeout_s,
        )

    async def _send(self, method: str, path: str, out: type[T] | Any, **kw: Any) -> T:
        try:
            r = await self._client.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise RuntimeError(f"the phone edge is unreachable: {type(e).__name__}") from e
        if r.is_error:
            try:
                body = r.json()
            except ValueError:
                body = {}
            body = body if isinstance(body, dict) else {}
            detail = body.get("detail") if isinstance(body.get("detail"), str) else r.reason_phrase
            raise RuntimeError(scrub(f"the phone edge refused ({r.status_code}): {detail}{_hint(body)}"))
        return TypeAdapter(out).validate_python(r.json())

    async def status(self) -> PhoneStatus:
        return await self._send("GET", "/status", PhoneStatus)

    async def calls(self) -> list[PhoneCall]:
        return await self._send("GET", "/calls", list[PhoneCall])

    async def dial_number(self, number: str) -> DialResult:
        return await self._send("POST", "/calls", DialResult, json={"number": number})

    async def dial_contact(self, name: str, label: str | None) -> DialResult:
        return await self._send("POST", "/calls/contact", DialResult, json={"name": name, "label": label})

    async def answer_call(self, call_id: str | None) -> CallActionResult:
        return await self._send("POST", "/calls/answer", CallActionResult, json={"call_id": call_id})

    async def hang_up(self, call_id: str | None) -> CallActionResult:
        return await self._send("POST", "/calls/hangup", CallActionResult, json={"call_id": call_id})

    async def hang_up_all(self) -> CallActionResult:
        return await self._send("POST", "/calls/hangup-all", CallActionResult)

    async def put_on_hold(self) -> CallActionResult:
        return await self._send("POST", "/calls/hold", CallActionResult)

    async def release_on_hold(self) -> CallActionResult:
        return await self._send("POST", "/calls/unhold", CallActionResult)

    async def send_tones(self, tones: str) -> CallActionResult:
        return await self._send("POST", "/calls/tones", CallActionResult, json={"tones": tones})

    async def missed_calls(self, limit: int) -> list[CallHistoryEntry]:
        return await self._send("GET", "/calls/missed", list[CallHistoryEntry], params={"limit": limit})

    async def last_called(self) -> CallHistoryEntry | None:
        return await self._send("GET", "/calls/last", CallHistoryEntry | None)

    async def get_contacts(self, refresh: bool) -> ContactList:
        return await self._send("GET", "/contacts", ContactList, params={"refresh": str(refresh).lower()})

    async def get_number(self, name: str) -> ContactMatch:
        return await self._send("GET", f"/contacts/{quote(name, safe='')}/number", ContactMatch)

    async def refresh_contacts(self) -> ContactsRefreshResult:
        return await self._send("POST", "/contacts/refresh", ContactsRefreshResult)

    async def connect(self) -> BluetoothState:
        return await self._send("POST", "/bluetooth/connect", BluetoothState)

    async def disconnect(self) -> BluetoothState:
        return await self._send("POST", "/bluetooth/disconnect", BluetoothState)

    async def recent_events(self, limit: int, type: str | None) -> list[CloudEvent]:
        params: dict[str, Any] = {"limit": limit} | ({"type": type} if type else {})
        return await self._send("GET", "/events/recent", list[CloudEvent], params=params)

    async def relay_status(self) -> KafkaRelayStatus:
        return await self._send("GET", "/events/relay", KafkaRelayStatus)

    async def aclose(self) -> None:
        await self._client.aclose()
