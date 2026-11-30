"""ServiceNow adapter (Table API) for the `Ticketing` port. Tickets are records in `ticketing.servicenow_table`
(default `incident`).

- Create: POST /api/now/table/<table>. The channel leads the short description ("[CH-04] ..."), MIVA's incident
  id goes in correlation_id, priority maps to impact + urgency, related tickets go in the work notes.
- Search: GET /api/now/table/<table>, open = active=true.
- Update: work notes and state (6 resolved, 7 closed) via PATCH on the record's sys_id.
The instance URL and user are config (ticketing.servicenow_url / servicenow_user); SERVICENOW_PASSWORD is in .env.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import httpx
from miva_config import Settings
from miva_contracts.tickets import Ticket, TicketDraft, TicketPriority, TicketQuery, TicketStatus
from miva_observability import get_logger

from .http import TicketSystemError, send

log = get_logger(__name__)
SYSTEM = "servicenow"
FIELDS = (
    "sys_id,number,short_description,description,active,state,impact,urgency,correlation_id,"
    "sys_created_on,sys_updated_on"
)
# priority -> (impact, urgency): ServiceNow derives its priority from these two
IMPACT_URGENCY: dict[TicketPriority, tuple[str, str]] = {
    "critical": ("1", "1"),
    "high": ("1", "2"),
    "medium": ("2", "2"),
    "low": ("3", "3"),
}
STATE = {"resolved": "6", "closed": "7"}
_CHANNEL = re.compile(r"^\[([^\]]{1,40})\]\s*")


def _ts(v: str | None) -> datetime:
    try:
        return datetime.strptime(v or "", "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return datetime.now(UTC)


class ServiceNowTicketing:
    system = SYSTEM

    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        t = cfg.ticketing
        if not t.servicenow_url or not t.servicenow_user or cfg.servicenow_password is None:
            raise RuntimeError(
                "ServiceNow needs ticketing.servicenow_url, ticketing.servicenow_user and SERVICENOW_PASSWORD in .env"
            )
        self.base, self.table = t.servicenow_url.rstrip("/"), t.servicenow_table
        self._client = client or httpx.AsyncClient(
            base_url=self.base,
            auth=(t.servicenow_user, cfg.servicenow_password.get_secret_value()),
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            timeout=t.timeout_s,
        )

    @property
    def _path(self) -> str:
        return f"/api/now/table/{self.table}"

    def _ticket(self, rec: dict[str, Any]) -> Ticket:
        short = rec.get("short_description") or ""
        m = _CHANNEL.match(short)
        state, active = str(rec.get("state") or ""), str(rec.get("active", "true")).lower() == "true"
        status: TicketStatus = "open" if active else ("resolved" if state == "6" else "closed")
        pair = (str(rec.get("impact") or ""), str(rec.get("urgency") or ""))
        prio = next((p for p, iu in IMPACT_URGENCY.items() if iu == pair), "medium")
        return Ticket(
            id=rec["number"],
            system=SYSTEM,
            title=short[m.end() :] if m else short,
            description=(rec.get("description") or "")[:4000],
            channel=m.group(1) if m else None,
            status=status,
            priority=prio,
            incident_id=rec.get("correlation_id") or None,
            url=f"{self.base}/nav_to.do?uri={self.table}.do?sys_id={rec.get('sys_id', '')}",
            created_at=_ts(rec.get("sys_created_on")),
            updated_at=_ts(rec.get("sys_updated_on")),
        )

    async def _sys_id(self, number: str) -> str:
        r = await send(
            self._client,
            SYSTEM,
            "GET",
            self._path,
            params={"sysparm_query": f"number={number}", "sysparm_limit": 1, "sysparm_fields": "sys_id"},
        )
        rows = r.json().get("result", [])
        if not rows:
            raise TicketSystemError(f"servicenow: no record {number}")
        return rows[0]["sys_id"]

    async def create_ticket(self, draft: TicketDraft) -> Ticket:
        impact, urgency = IMPACT_URGENCY[draft.priority]
        body = {
            "short_description": (f"[{draft.channel}] " if draft.channel else "") + draft.title,
            "description": draft.description,
            "impact": impact,
            "urgency": urgency,
            "correlation_id": draft.incident_id or "",
            "correlation_display": "MIVA",
        }
        if draft.related:
            body["work_notes"] = f"Related open tickets on this channel: {', '.join(draft.related)}"
        r = await send(self._client, SYSTEM, "POST", self._path, json=body, params={"sysparm_fields": FIELDS})
        t = self._ticket(r.json()["result"])
        t = t.model_copy(update={"severity": draft.severity, "related": draft.related})
        log.info("ticket created", extra={"system": SYSTEM, "ticket_id": t.id, "related": len(draft.related)})
        return t

    async def update_ticket(self, ticket_id: str, comment: str | None, status: TicketStatus | None) -> Ticket:
        body: dict[str, str] = {}
        if comment:
            body["work_notes"] = comment
        if status in STATE:
            body["state"] = STATE[status]
            body["close_notes"] = comment or "Closed by MIVA"
        sys_id = await self._sys_id(ticket_id)
        r = await send(
            self._client, SYSTEM, "PATCH", f"{self._path}/{sys_id}", json=body, params={"sysparm_fields": FIELDS}
        )
        log.info("ticket updated", extra={"system": SYSTEM, "ticket_id": ticket_id, "status": status})
        return self._ticket(r.json()["result"])

    async def search_tickets(self, query: TicketQuery) -> list[Ticket]:
        q = []
        if query.open_only:
            q.append("active=true")
        if query.channel:
            q.append(f"short_descriptionSTARTSWITH[{query.channel}]")
        for w in (query.text or "").split()[:8]:
            q.append(f"short_descriptionLIKE{w.replace('^', ' ')}")
        q.append("ORDERBYDESCsys_created_on")
        r = await send(
            self._client,
            SYSTEM,
            "GET",
            self._path,
            params={"sysparm_query": "^".join(q), "sysparm_limit": query.limit, "sysparm_fields": FIELDS},
        )
        found = [self._ticket(rec) for rec in r.json().get("result", [])]
        log.debug("tickets searched", extra={"system": SYSTEM, "channel": query.channel, "found": len(found)})
        return found

    async def aclose(self) -> None:
        await self._client.aclose()
