"""Simulated pager for the `Pager` port: records the page and logs it. A real paging service (phone / SMS / app
push) plugs in behind the same port. Who gets paged is decided by the backend from policies/oncall.yaml."""

from __future__ import annotations

from datetime import UTC, datetime

from miva_observability import get_logger

log = get_logger(__name__)


class SimulatedPager:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def page(self, team: str, person: str, incident_id: str, summary: str) -> dict:
        page = {
            "page_id": f"PG-{len(self.sent) + 1:04d}",
            "team": team,
            "person": person,
            "incident_id": incident_id,
            "sent_at": datetime.now(UTC).isoformat(),
            "delivered": True,
            "summary": summary[:300],
        }
        self.sent.append(page)
        log.info("page sent (simulated)", extra={"page_id": page["page_id"], "team": team, "incident_id": incident_id})
        return {k: v for k, v in page.items() if k != "summary"}
