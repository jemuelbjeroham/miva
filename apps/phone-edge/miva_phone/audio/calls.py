"""Which calls are up, from the phone edge's own call events (miva_phone on this VM, bearer PHONE_EDGE_TOKEN).

- `CallTracker`: folds call events into the calls that are connected now (subject -> `LiveCall`). A call is streamed
  from `call.active` until `call.ended` / `call.missed`; `call.held` keeps it (the caller is still there).
- `EdgeCallEvents`: on every (re)connect a snapshot (the edge's recent call events, folded in one go so a call that
  already ended is never started), then the live stream (`GET /events?types=call.`, SSE, Last-Event-ID resume).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

import httpx
from miva_contracts.events import CloudEvent, event_name

log = logging.getLogger(__name__)
CONNECTED = ("call.active", "call.held", "call.resumed", "call.dtmf_sent")
OVER = ("call.ended", "call.missed")


@dataclass(frozen=True)
class LiveCall:
    subject: str  # call/c-<12 hex>
    call_id: str  # the phone's call object (call1, ...)
    direction: str  # outgoing | incoming
    number: str | None = None  # the other party, as the phone reports it (sent to miva-wss only)
    name: str | None = None


def _base(ev: CloudEvent) -> str:
    return event_name(ev.type).rsplit(".v", 1)[0]


class CallTracker:
    @classmethod
    def from_events(cls, events: list[CloudEvent]) -> CallTracker:
        t = cls()
        for ev in events:
            t.apply(ev)
        return t

    def __init__(self) -> None:
        self.live: dict[str, LiveCall] = {}
        self._direction: dict[str, str] = {}
        self._line: dict[str, str] = {}
        self._party: dict[str, tuple[str | None, str | None]] = {}

    def apply(self, ev: CloudEvent) -> tuple[str, LiveCall | None] | None:
        """('start', call) | ('stop', None) for the subject, or None when nothing changes."""
        name, subject, data = _base(ev), ev.subject, ev.data or {}
        if not subject.startswith("call/"):
            return None
        if name in ("call.incoming", "call.waiting"):
            self._direction[subject] = "incoming"
        elif name == "call.dialing":
            self._direction[subject] = "outgoing"
        if line := data.get("line") or data.get("call_id"):
            self._line[subject] = str(line)
        if data.get("number") or data.get("name"):
            num, nm = self._party.get(subject, (None, None))
            self._party[subject] = (data.get("number") or num, data.get("name") or nm)
        if name in CONNECTED and subject not in self.live:
            number, name = self._party.get(subject, (None, None))
            call = LiveCall(subject, self._line.get(subject, subject), self._direction.get(subject, "outgoing"),
                            number, name)  # fmt: skip
            self.live[subject] = call
            return "start", call
        if name in OVER:
            self._direction.pop(subject, None)
            self._line.pop(subject, None)
            self._party.pop(subject, None)
            if self.live.pop(subject, None) is not None:
                return "stop", None
        return None


def parse_sse(lines: list[str]) -> tuple[str | None, str | None]:
    """One SSE event's lines -> (id, data)."""
    eid = data = None
    for line in lines:
        if line.startswith("id:"):
            eid = line[3:].strip()
        elif line.startswith("data:"):
            data = (data + "\n" if data else "") + line[5:].lstrip()
    return eid, data


class EdgeCallEvents:
    def __init__(self, base_url: str, token: str | None, *, backoff_max_s: float = 10.0,
                 transport: httpx.AsyncBaseTransport | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:  # fmt: skip
        self.base_url, self.backoff_max_s, self.sleep = base_url.rstrip("/"), backoff_max_s, sleep
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.transport = transport
        self.last_id: str | None = None

    async def recent(self, client: httpx.AsyncClient) -> list[CloudEvent]:
        r = await client.get("/events/recent", params={"limit": 200, "type": "call."})
        r.raise_for_status()
        return [CloudEvent.model_validate(e) for e in r.json()]

    async def follow(self) -> AsyncIterator[list[CloudEvent] | CloudEvent]:
        """On every (re)connect: the recent call events as one list (a snapshot); then each live event, forever."""
        delay = 0.5
        while True:
            try:
                async with httpx.AsyncClient(base_url=self.base_url, headers=self.headers, transport=self.transport,
                                             timeout=httpx.Timeout(10.0, read=None)) as client:  # fmt: skip
                    yield await self.recent(client)
                    headers = {"Last-Event-ID": self.last_id} if self.last_id else {}
                    params = {"types": "call.,audio."}  # audio.transport_changed: the call moved to the handset
                    async with client.stream("GET", "/events", params=params, headers=headers) as r:
                        r.raise_for_status()
                        delay = 0.5
                        lines: list[str] = []
                        async for line in r.aiter_lines():
                            if line:
                                lines.append(line)
                                continue
                            eid, data = parse_sse(lines)
                            lines = []
                            if data:
                                ev = CloudEvent.model_validate(json.loads(data))
                                self.last_id = eid or ev.id
                                yield ev
            except (httpx.HTTPError, ValueError) as e:
                log.warning("edge call events unavailable: retrying", extra={"error": type(e).__name__,
                                                                            "retry_s": delay})  # fmt: skip
            await self.sleep(delay)
            delay = min(delay * 2, self.backoff_max_s)
