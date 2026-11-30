"""Shared HTTP plumbing for the real ticket systems: one client, clear errors, no secrets in messages or logs."""

from __future__ import annotations

import time

import httpx
from miva_observability import get_logger

log = get_logger(__name__)


class TicketSystemError(RuntimeError):
    """The ticket system refused or failed a call. The message never carries credentials."""


async def send(client: httpx.AsyncClient, system: str, method: str, path: str, **kw) -> httpx.Response:
    t0 = time.perf_counter()
    try:
        r = await client.request(method, path, **kw)
    except httpx.HTTPError as e:
        log.warning("ticket system unreachable", extra={"system": system, "path": path, "error": type(e).__name__})
        raise TicketSystemError(f"{system} unreachable: {type(e).__name__}") from e
    ms = round((time.perf_counter() - t0) * 1000)
    if r.status_code >= 400:
        log.warning("ticket system error", extra={"system": system, "path": path, "status": r.status_code, "ms": ms})
        hint = {401: "check the credentials", 403: "the account lacks permission", 404: "not found"}.get(
            r.status_code, ""
        )
        raise TicketSystemError(f"{system} returned {r.status_code}{': ' + hint if hint else ''}")
    log.debug("ticket system call", extra={"system": system, "method": method, "status": r.status_code, "ms": ms})
    return r
