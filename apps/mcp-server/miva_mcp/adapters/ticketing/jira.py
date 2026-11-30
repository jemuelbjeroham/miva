"""Jira Cloud adapter (REST API v3) for the `Ticketing` port.

- Create: POST /rest/api/3/issue (summary, ADF description, labels). Related tickets are linked ("Relates").
- Search: GET /rest/api/3/search/jql, open = statusCategory != Done.
- Update: comment (POST .../comment) and status via the first transition into the Done category.
MIVA's metadata rides on labels: `miva-channel-<channel>`, `miva-incident-<id>`, `miva-sev-<SEV>`,
`miva-priority-<p>`. Priority is a label, not Jira's priority field, so it works on any project scheme.
The site URL and user are config (ticketing.jira_url / jira_email); JIRA_API_TOKEN lives in .env.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
from miva_config import Settings
from miva_contracts import Severity
from miva_contracts.tickets import Ticket, TicketDraft, TicketQuery, TicketStatus
from miva_observability import get_logger

from .http import TicketSystemError, send

log = get_logger(__name__)
SYSTEM = "jira"
FIELDS = "summary,description,status,labels,created,updated"


def adf(text: str) -> dict[str, Any]:
    """Plain text -> Atlassian Document Format (one paragraph per line)."""
    lines = text.splitlines() or [""]
    content = [{"type": "paragraph", "content": [{"type": "text", "text": ln}] if ln else []} for ln in lines]
    return {"type": "doc", "version": 1, "content": content}


def adf_text(node: Any) -> str:
    """ADF -> plain text (paragraphs on their own lines)."""
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return str(node.get("text", ""))
    inner = "".join(adf_text(c) for c in node.get("content", []) or [])
    return inner + ("\n" if node.get("type") == "paragraph" else "")


def _label(s: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in s)


def _ts(v: str | None) -> datetime:
    if not v:
        return datetime.now(UTC)
    try:
        return datetime.fromisoformat(v.replace("+0000", "+00:00").replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)


class JiraTicketing:
    system = SYSTEM

    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        t = cfg.ticketing
        if not t.jira_url or not t.jira_email or cfg.jira_api_token is None:
            raise RuntimeError("Jira needs ticketing.jira_url, ticketing.jira_email and JIRA_API_TOKEN in .env")
        self.base, self.project, self.issue_type = t.jira_url.rstrip("/"), t.jira_project_key, t.jira_issue_type
        self.channel_prefix = t.jira_channel_label_prefix
        self._client = client or httpx.AsyncClient(
            base_url=self.base,
            auth=(t.jira_email, cfg.jira_api_token.get_secret_value()),
            headers={"Accept": "application/json"},
            timeout=t.timeout_s,
        )

    # ------------------------------------------------------------------ mapping
    def _labels(self, d: TicketDraft) -> list[str]:
        out = [f"miva-priority-{d.priority}"]
        if d.channel:
            out.append(_label(self.channel_prefix + d.channel))
        if d.incident_id:
            out.append(_label(f"miva-incident-{d.incident_id}"))
        if d.severity:
            out.append(f"miva-sev-{d.severity.value}")
        return out

    def _ticket(self, issue: dict[str, Any]) -> Ticket:
        f = issue.get("fields") or {}
        labels: list[str] = f.get("labels") or []

        def tag(prefix: str) -> str | None:
            return next((lb[len(prefix) :] for lb in labels if lb.startswith(prefix)), None)

        done = ((f.get("status") or {}).get("statusCategory") or {}).get("key") == "done"
        sev, prio = tag("miva-sev-"), tag("miva-priority-")
        key = issue["key"]
        return Ticket(
            id=key,
            system=SYSTEM,
            title=f.get("summary") or "",
            description=adf_text(f.get("description")).strip()[:4000],
            channel=tag(self.channel_prefix),
            status="closed" if done else "open",
            priority=prio if prio in ("low", "medium", "high", "critical") else "medium",
            severity=Severity(sev) if sev in Severity.__members__ else None,
            incident_id=tag("miva-incident-"),
            url=f"{self.base}/browse/{key}",
            created_at=_ts(f.get("created")),
            updated_at=_ts(f.get("updated")),
        )

    async def _get(self, key: str) -> Ticket:
        r = await send(self._client, SYSTEM, "GET", f"/rest/api/3/issue/{key}", params={"fields": FIELDS})
        return self._ticket(r.json())

    # ------------------------------------------------------------------ port
    async def create_ticket(self, draft: TicketDraft) -> Ticket:
        desc = draft.description + (f"\n\nRelated tickets: {', '.join(draft.related)}" if draft.related else "")
        body = {
            "fields": {
                "project": {"key": self.project},
                "issuetype": {"name": self.issue_type},
                "summary": draft.title,
                "description": adf(desc),
                "labels": self._labels(draft),
            }
        }
        r = await send(self._client, SYSTEM, "POST", "/rest/api/3/issue", json=body)
        key = r.json()["key"]
        for other in draft.related:  # best effort: the related keys are in the description either way
            try:
                link = {"type": {"name": "Relates"}, "inwardIssue": {"key": key}, "outwardIssue": {"key": other}}
                await send(self._client, SYSTEM, "POST", "/rest/api/3/issueLink", json=link)
            except TicketSystemError:
                log.warning("jira link failed", extra={"ticket_id": key, "related": other})
        log.info("ticket created", extra={"system": SYSTEM, "ticket_id": key, "related": len(draft.related)})
        return await self._get(key)

    async def update_ticket(self, ticket_id: str, comment: str | None, status: TicketStatus | None) -> Ticket:
        if comment:
            await send(
                self._client, SYSTEM, "POST", f"/rest/api/3/issue/{ticket_id}/comment", json={"body": adf(comment)}
            )
        if status in ("resolved", "closed"):
            r = await send(self._client, SYSTEM, "GET", f"/rest/api/3/issue/{ticket_id}/transitions")
            done = next(
                (
                    t
                    for t in r.json().get("transitions", [])
                    if ((t.get("to") or {}).get("statusCategory") or {}).get("key") == "done"
                ),
                None,
            )
            if done is None:
                raise TicketSystemError(f"jira: no transition to a done status on {ticket_id}")
            await send(
                self._client,
                SYSTEM,
                "POST",
                f"/rest/api/3/issue/{ticket_id}/transitions",
                json={"transition": {"id": done["id"]}},
            )
        log.info("ticket updated", extra={"system": SYSTEM, "ticket_id": ticket_id, "status": status})
        return await self._get(ticket_id)

    async def search_tickets(self, query: TicketQuery) -> list[Ticket]:
        clauses = [f'project = "{self.project}"']
        if query.channel:
            clauses.append(f'labels = "{_label(self.channel_prefix + query.channel)}"')
        if query.open_only:
            clauses.append("statusCategory != Done")
        if query.text:
            clauses.append(f'text ~ "{query.text.replace(chr(34), " ")}"')
        jql = " AND ".join(clauses) + " ORDER BY created DESC"
        r = await send(
            self._client,
            SYSTEM,
            "GET",
            "/rest/api/3/search/jql",
            params={"jql": jql, "fields": FIELDS, "maxResults": query.limit},
        )
        found = [self._ticket(i) for i in r.json().get("issues", [])]
        log.debug("tickets searched", extra={"system": SYSTEM, "channel": query.channel, "found": len(found)})
        return found

    async def aclose(self) -> None:
        await self._client.aclose()
