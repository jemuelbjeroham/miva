"""The audit trail of who did what: one structured log line per sign-in, sign-out, user change and decision, with
the actor's username, display name and role (`audit: true`, logger `miva.audit`). Never a password or a token."""

from __future__ import annotations

import logging

from miva_contracts.auth import Principal

log = logging.getLogger("miva.audit")


def audit(action: str, who: Principal | None, **fields: object) -> None:
    actor = {"actor": who.username, "actor_name": who.display_name, "actor_role": who.role} if who else {}
    log.info(action, extra={"audit": True, "action": action, **actor, **fields})
