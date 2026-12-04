"""Caller agent (backend side): phones the on-call ladder when an incident pages (policies/severity.yaml `page`:
SEV1 on air now, SEV2 imminent). Deterministic code, no model:

    team    = the incident's owning team (routing.yaml via the detector), else the fallback team
    people  = that team's primary, then secondary (policies/oncall.yaml)
    call    = MCP `phone_call` (agent backend: policy, kill switch, limits, audit) -> the caller agent service
              (apps/caller-agent), which looks the numbers up in its private directory and rings them in order

The alarm summary goes along as UNTRUSTED text: the caller agent only reads it aloud, cleaned. Who answered and who
took the incident come back as POST /calls/events and land on the timeline. Writes only the timeline.
Runs standalone: `await CallerAgent(store, tools, policy, roster).run(incident_id)`.
"""

from __future__ import annotations

from dataclasses import dataclass

from miva_contracts.caller import PhoneCallRequest, PhoneCallResult
from miva_observability import get_logger

from ..clients.mcp import ToolCaller
from ..operator.oncall import OnCallRoster
from ..orchestrator.policy import Policy
from ..state.store import StateStore

log = get_logger(__name__)
NAME = "caller_agent"
PHONE_CALL = "phone_call"


@dataclass(frozen=True)
class CallerOutcome:
    status: str  # done | failed (the controller records a failed run)
    detail: str
    call_id: str | None = None
    error: str | None = None


class CallerAgent:
    name = NAME

    def __init__(self, store: StateStore, tools: ToolCaller, policy: Policy, roster: OnCallRoster) -> None:
        self.store, self.tools, self.policy, self.roster = store, tools, policy, roster

    def _name(self, email: str) -> str:
        return next((p.get("display_name", email) for p in self.policy.people if p.get("email") == email), email)

    async def run(self, incident_id: str) -> CallerOutcome:
        st = await self.store.get(incident_id)
        if st is None:
            return CallerOutcome("failed", "unknown incident", error="unknown incident")
        det = st.detection
        team = (det.owning_team if det else None) or self.policy.fallback_team
        people = self.roster.ladder(team)
        if not people:
            msg = f"nobody on call for {team.value}: no one was phoned"
            await self.store.add_timeline(incident_id, NAME, msg)
            log.error("no on-call ladder", extra={"team": team.value})
            return CallerOutcome("failed", msg, error=msg)
        req = PhoneCallRequest(
            incident_id=incident_id,
            people=people,
            severity=st.severity.label if st.severity else None,
            channel=st.channel,
            on_air=bool(det and det.signal.facts.get("on_air")),
            team=team.value,
            summary=st.summary[:300],
        )
        res = await self.tools.call(PHONE_CALL, incident_id, req.model_dump(mode="json", exclude={"incident_id"}))
        ladder = ", then ".join(self._name(p) for p in people)
        if not res.ok:
            msg = f"could not phone the on-call {team.value} ({ladder}): {res.error or res.status}"
            await self.store.add_timeline(incident_id, NAME, msg)
            log.warning("phone call not made", extra={"status": res.status, "error": res.error})
            return CallerOutcome("failed", msg, error=res.error or str(res.status))
        out = PhoneCallResult.model_validate(res.output or {})
        call_id = out.call.call_id if out.call else None
        if out.accepted:
            msg = f"phoning on-call {team.value}: {ladder} ({out.detail})"
        elif out.deduped:
            msg = f"on-call {team.value} already being phoned about this incident"
        else:
            msg = f"could not phone the on-call {team.value} ({ladder}): {out.detail}"
        await self.store.add_timeline(incident_id, NAME, msg)
        log.info("caller agent", extra={"accepted": out.accepted, "deduped": out.deduped, "call_id": call_id})
        if out.accepted or out.deduped:
            return CallerOutcome("done", msg, call_id)
        return CallerOutcome("failed", msg, call_id, error=out.detail)
