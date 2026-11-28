"""Per-task log context (incident_id, session_id, ...). Uses contextvars, so it is safe across asyncio tasks."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_ctx: ContextVar[dict[str, Any]] = ContextVar("miva_log_ctx", default={})  # noqa: B039 - never mutated in place


def current_context() -> dict[str, Any]:
    return _ctx.get()


@contextmanager
def bind_context(**fields: Any) -> Iterator[None]:
    token = _ctx.set({**_ctx.get(), **{k: v for k, v in fields.items() if v is not None}})
    try:
        yield
    finally:
        _ctx.reset(token)
