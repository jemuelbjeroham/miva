"""Fakes for backend tests and offline runs: models, MCP tools, voice agent, Jev. No network."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from miva_contracts import ActionResult, JoinRequest, LogEvent, Side

from ..classifiers.jev_client import JevAnswers, JevError


class FakeLLM:
    """Returns a canned object per schema (or raises it, if it is an exception). Records every call."""

    def __init__(self, replies: dict[type, Any] | None = None) -> None:
        self.replies = replies or {}
        self.calls: list[tuple[type, str, str]] = []

    async def generate(self, schema, system: str, user: str):
        self.calls.append((schema, system, user))
        r = self.replies.get(schema)
        if r is None:
            raise RuntimeError(f"FakeLLM has no reply for {schema.__name__}")
        if isinstance(r, BaseException):
            raise r
        return r(user) if callable(r) else r


class FakeTools:
    def __init__(self, results: dict[str, ActionResult | Callable[[dict], ActionResult]] | None = None) -> None:
        self.results = results or {}
        self.calls: list[tuple[str, str, dict]] = []

    async def call(self, tool: str, incident_id: str, args: dict[str, Any]) -> ActionResult:
        self.calls.append((tool, incident_id, args))
        r = self.results.get(tool)
        if r is None:
            return ActionResult(ok=False, tool=tool, error="not faked")
        return r(args) if callable(r) else r


def meeting_ok(url: str = "https://meet.google.com/abc-defg-hij") -> ActionResult:
    return ActionResult(ok=True, tool="meeting_create", output={"meet_url": url, "event_id": "evt-1"})


class FakeVoice:
    def __init__(self, fail: bool = False) -> None:
        self.joins: list[JoinRequest] = []
        self.fail = fail

    async def join(self, req: JoinRequest):
        if self.fail:
            raise ConnectionError("voice agent down")
        self.joins.append(req)
        return {"active": True}


class FakeJev:
    """Answers each noul with a fixed probability, or fails like the real client."""

    def __init__(self, nouls: dict[str, float] | None = None, error: str | None = None) -> None:
        self.nouls, self.error = nouls or {}, error
        self.requests: list[tuple[dict, dict]] = []

    async def ask(self, state: dict, questions: dict) -> JevAnswers:
        self.requests.append((state, questions))
        if self.error:
            raise JevError(self.error)
        return JevAnswers(
            model="jev-1.14.0",
            answers={q: {"type": "noul", "noul": self.nouls.get(q, 0.05)} for q in questions},
        )


class Clock:
    """Settable clock for windows and rules."""

    def __init__(self, start: datetime | None = None) -> None:
        self.t = start or datetime(2026, 11, 30, 21, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.t

    def advance(self, s: float) -> datetime:
        self.t += timedelta(seconds=s)
        return self.t


def event(clock: Clock, system: str, channel: str = "CH-04", side: Side | None = Side.A, level="INFO", **attrs):
    return LogEvent(ts=clock(), system=system, channel=channel, side=side, level=level, message=system, attrs=attrs)
