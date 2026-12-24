"""Incoming calls: MIVA answers the owner's phone while auto-answer is on (the owner's switch, auto_answer.py;
phone_audio.auto_answer is its default).

Follows the phone edge's live call events (`GET /events?types=call.`, bearer PHONE_EDGE_TOKEN, SSE): on
`call.incoming` it lets the phone ring phone_audio.answer_after_s, then calls the caller agent's MCP tool
answer_incoming_call (agent phone_caller, through the dispatcher) for that call, if auto-answer is still on then
(off: the call is left ringing for the owner). Deciding to answer is code, not a model. Just before it answers, the
desk claims the call (`claim`): miva-wss joins only calls that are MIVA's, so a call the owner answers on the handset
stays theirs. The call then goes active and the edge opens its audio socket: the caller agent takes it from there.
A second call while one is up (`call.waiting`) is never answered by MIVA.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
from miva_contracts.events import CloudEvent, event_name
from miva_contracts.phone import mask

from ..conversation.tools import ToolCall

log = logging.getLogger(__name__)
ANSWER = "answer_incoming_call"


async def follow_call_events(base_url: str, token: str | None, *, transport: httpx.AsyncBaseTransport | None = None,
                             sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                             backoff_max_s: float = 10.0) -> AsyncIterator[CloudEvent]:  # fmt: skip
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    delay, last_id = 0.5, None
    while True:
        try:
            async with httpx.AsyncClient(base_url=base_url, headers=headers, transport=transport,
                                         timeout=httpx.Timeout(10.0, read=None)) as c:  # fmt: skip
                h = {"Last-Event-ID": last_id} if last_id else {}
                async with c.stream("GET", "/events", params={"types": "call."}, headers=h) as r:
                    r.raise_for_status()
                    delay, data = 0.5, None
                    async for line in r.aiter_lines():
                        if line.startswith("data:"):
                            data = line[5:].strip()
                        elif not line and data:
                            ev = CloudEvent.model_validate(json.loads(data))
                            last_id, data = ev.id, None
                            yield ev
        except (httpx.HTTPError, ValueError) as e:
            log.warning("phone edge events unavailable: retrying", extra={"error": type(e).__name__})
        await sleep(delay)
        delay = min(delay * 2, backoff_max_s)


class IncomingDesk:
    def __init__(
        self,
        events: Callable[[], AsyncIterator[CloudEvent]],
        toolbox: Callable[[str], Any],
        *,
        answer_after_s: float = 1.5,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        enabled: Callable[[], Awaitable[bool]] | None = None,  # the auto-answer switch; None = always on
        claim: Callable[[str], Awaitable[None]] | None = None,  # marks a call as MIVA's (call store), before answering
    ) -> None:
        self.events, self.toolbox, self.answer_after_s, self.sleep = events, toolbox, answer_after_s, sleep
        self.enabled, self.claim = enabled, claim
        self.left_ringing: list[str] = []
        self.ringing: dict[str, asyncio.Task] = {}
        self.answered: list[str] = []

    async def run(self) -> None:
        async for ev in self.events():
            name = event_name(ev.type).rsplit(".v", 1)[0]
            if name == "call.incoming" and ev.subject not in self.ringing:
                self.ringing[ev.subject] = asyncio.create_task(self._answer(ev))
            elif name in ("call.active", "call.ended", "call.missed") and ev.subject in self.ringing:
                self.ringing.pop(ev.subject).cancel()  # answered (by MIVA, or on the handset first) or gone

    async def _answer(self, ev: CloudEvent) -> None:
        line = str((ev.data or {}).get("line") or "")
        await self.sleep(self.answer_after_s)
        if self.enabled is not None and not await self.enabled():  # checked as it would answer: a flip counts
            self.left_ringing.append(ev.subject)
            log.info("incoming call: auto-answer is off, left ringing", extra={"subject": ev.subject})
            return
        if self.claim is not None:
            try:
                await self.claim(ev.subject)
            except Exception as e:  # noqa: BLE001 - unclaimed, MIVA would not join it: leave it ringing for the owner
                self.left_ringing.append(ev.subject)
                log.warning("incoming call: could not claim it, left ringing", extra={"subject": ev.subject,
                            "error": type(e).__name__})  # fmt: skip
                return
        box = self.toolbox(f"incoming:{ev.subject.rsplit('/', 1)[-1]}")
        try:
            res = await box.call_raw(ToolCall("answer", ANSWER, {"call_id": line}))
        finally:
            await box.aclose()
        number = (ev.data or {}).get("number")
        log.info("incoming call: MIVA answers", extra={"subject": ev.subject, "ok": bool(res.get("ok")),
                 "from": mask(number) if number else None, "error": res.get("error")})  # fmt: skip
        if res.get("ok"):
            self.answered.append(ev.subject)
