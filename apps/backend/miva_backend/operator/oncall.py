"""On-call pager: `call_oncall_sre` lands here. Who gets paged is decided by code, never by a model:

    team   = the owning team of the channel's open incident (routing.yaml via the detector), else fallback_team
    person = that team's primary in policies/oncall.yaml (SIMULATED rota)
    dedupe = one page per channel per `operator.page_dedupe_s`; a repeat within it is reported, not sent
The page itself goes through the MCP server (`page_team`, agent backend): policy, kill switch and audit apply.
Dedupe is per backend process (in memory); with several instances the same channel could be paged once per
instance within the window.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml
from miva_contracts import Team
from miva_contracts.operator import OnCallPageRequest, OnCallPageResult
from miva_observability import get_logger

from ..clients.mcp import ToolCaller
from ..orchestrator.policy import Policy
from ..state.store import StateStore
from .lookup import open_incidents

log = get_logger(__name__)
NAME = "oncall_pager"


@dataclass(frozen=True)
class OnCallRoster:
    primary: dict[Team, str]
    secondary: dict[Team, str] = field(default_factory=dict)

    @classmethod
    def load(cls, policy_dir: Path) -> OnCallRoster:
        data = yaml.safe_load((policy_dir / "oncall.yaml").read_text()) or {}
        teams = data.get("teams") or {}
        primary = {Team(k): v["primary"] for k, v in teams.items()}
        secondary = {Team(k): v["secondary"] for k, v in teams.items() if v.get("secondary")}
        log.info("on-call rota loaded", extra={"teams": len(primary)})
        return cls(primary, secondary)

    def person_for(self, team: Team) -> str | None:
        return self.primary.get(team)

    def ladder(self, team: Team) -> list[str]:
        """Who to phone, in order: the team's primary, then its secondary (once each)."""
        out = [p for p in (self.primary.get(team), self.secondary.get(team)) if p]
        return list(dict.fromkeys(out))


class OnCallPager:
    name = NAME

    def __init__(
        self,
        store: StateStore,
        policy: Policy,
        roster: OnCallRoster,
        tools: ToolCaller,
        *,
        dedupe_s: float,
        clock: Callable[[], datetime],
    ) -> None:
        self.store, self.policy, self.roster, self.tools = store, policy, roster, tools
        self.dedupe_s, self.clock = dedupe_s, clock
        self._last: dict[str, tuple[datetime, OnCallPageResult]] = {}

    def _display_name(self, email: str) -> str:
        return next((p.get("display_name", email) for p in self.policy.people if p.get("email") == email), email)

    async def page(self, req: OnCallPageRequest) -> OnCallPageResult:
        now = self.clock()
        prev = self._last.get(req.channel)
        if prev and (now - prev[0]).total_seconds() < self.dedupe_s:
            ago = round((now - prev[0]).total_seconds() / 60)
            log.info("page deduped", extra={"channel": req.channel, "minutes_ago": ago})
            return prev[1].model_copy(
                update={"paged": False, "deduped": True, "detail": f"already paged {ago} min ago; not paged again"}
            )

        incidents = await open_incidents(self.store, req.channel)
        inc = incidents[0] if incidents else None
        team = (inc.detection.owning_team if inc and inc.detection else None) or self.policy.fallback_team
        email = self.roster.person_for(team)
        if email is None:
            log.error("no one on call for team", extra={"team": team.value})
            return OnCallPageResult(paged=False, team=team, detail=f"no on-call person for {team.value}")
        scope = inc.incident_id if inc else f"channel:{req.channel}"
        summary = f"{req.channel}: {req.reason} (requested by {req.requested_by})"
        res = await self.tools.call("page_team", scope, {"team": team.value, "person": email, "summary": summary[:300]})
        name = self._display_name(email)
        if not res.ok:
            log.warning("page failed", extra={"team": team.value, "status": res.status, "error": res.error})
            return OnCallPageResult(
                paged=False, team=team, person=name, incident_id=inc and inc.incident_id, detail=res.error or "failed"
            )
        result = OnCallPageResult(
            paged=True, team=team, person=name, incident_id=inc and inc.incident_id, detail=f"paged {name}"
        )
        self._last[req.channel] = (now, result)
        if inc is not None:
            await self.store.add_timeline(
                inc.incident_id, NAME, f"on-call {team.value} paged ({name}) from the console"
            )
        log.info(
            "on-call paged",
            extra={"channel": req.channel, "team": team.value, "incident_id": inc and inc.incident_id},
        )
        return result
