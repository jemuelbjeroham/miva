"""Meeting manager agent: opens the incident bridge.

1. Invitees from policy (owning team's roles + shift leads for SEV1/2). Code picks them, never the model.
2. Gemini writes the title / impact / description from the incident facts (fenced). Template if no model.
3. MCP `meeting_create` (Calendar event + Meet link, invites emailed). `pending_approval` is kept as a state,
   so the approval pipeline can be wired in later without changing this agent.
4. Asks the voice agent to join, so MIVA is on the bridge when people arrive.
Writes only the `bridge` section of the incident state. Runs standalone: `await MeetingManager(...).run(id)`.
"""

from __future__ import annotations

import json
import re
from typing import Protocol

from miva_contracts import IncidentStatus, JoinRequest, Severity
from miva_contracts.incident import BridgeBrief, BridgeSection, IncidentState
from miva_contracts.untrusted import fence_untrusted
from miva_observability import get_logger

from ..clients.mcp import ToolCaller
from ..orchestrator.policy import Policy
from ..state.store import StateStore
from .llm import StructuredLLM, load_prompt

log = get_logger(__name__)
NAME = "meeting_manager"
_LINK = re.compile(r"(?:https?://|www\.)\S+", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def scrub(text: str) -> str:
    """No links or addresses in an invite: they could only come from untrusted text (logs, model output)."""
    return _EMAIL.sub("[address removed]", _LINK.sub("[link removed]", text))


def scrubbed(brief: BridgeBrief) -> BridgeBrief:
    clean = BridgeBrief(
        title=scrub(brief.title)[:120], description=scrub(brief.description)[:1500], impact=scrub(brief.impact)[:300]
    )
    if clean != brief:
        log.warning("bridge brief scrubbed: links or addresses removed")
    return clean


class BridgeJoiner(Protocol):
    async def join(self, req: JoinRequest): ...
    async def status(self): ...  # MeetingStatus: the meeting MIVA is in now, if any


def _same_meet(a: str | None, b: str | None) -> bool:
    norm = lambda u: (u or "").split("?", 1)[0].rstrip("/").lower()  # noqa: E731
    return bool(a and b) and norm(a) == norm(b)


def incident_facts(st: IncidentState) -> dict:
    det, sev = st.detection, st.severity
    return {
        "incident_id": st.incident_id,
        "severity": sev.label.value if sev else None,
        "channel": st.channel,
        "summary": st.summary,
        "detected_at": st.opened_at.isoformat(timespec="seconds"),
        "rule": det.rule_id if det else None,
        "side": det.signal.side.value if det and det.signal.side else None,
        "facts": det.signal.facts if det else {},
        "owning_team": det.owning_team.value if det and det.owning_team else None,
    }


def template_brief(st: IncidentState) -> BridgeBrief:
    sev = st.severity.label.value if st.severity else "SEV?"
    on_air = st.detection.signal.facts.get("on_air") if st.detection else None
    return BridgeBrief(
        title=f"{sev} {st.channel or ''}: {st.summary}"[:120],
        impact="On air now" if on_air else "No on-air impact confirmed yet",
        description=(
            f"Incident {st.incident_id} detected at {st.opened_at:%H:%M:%S} UTC.\n{st.summary}\n"
            "MIVA is gathering logs and drafting a troubleshooting plan, and is joining this call."
        ),
    )


class MeetingManager:
    name = NAME

    def __init__(
        self,
        store: StateStore,
        tools: ToolCaller,
        policy: Policy,
        *,
        llm: StructuredLLM | None = None,
        voice: BridgeJoiner | None = None,
        join_bridge: bool = True,
    ) -> None:
        self.store, self.tools, self.policy, self.llm, self.voice = store, tools, policy, llm, voice
        self.join_bridge = join_bridge

    async def _put(self, incident_id: str, section: BridgeSection) -> None:
        await self.store.put_section(incident_id, "bridge", section, writer=NAME)

    async def _brief(self, st: IncidentState) -> BridgeBrief:
        if self.llm is None:
            log.info("bridge brief from template (no model)")
            return template_brief(st)
        try:
            user = "Incident facts:\n" + fence_untrusted(json.dumps(incident_facts(st), default=str), "incident", 4000)
            brief = await self.llm.generate(BridgeBrief, load_prompt("meeting_manager"), user)
            log.info("bridge brief from model", extra={"title_chars": len(brief.title)})
            return brief
        except Exception:  # noqa: BLE001 - a missing brief must never block the bridge
            log.warning("bridge brief model failed; using template", extra={"incident_id": st.incident_id})
            return template_brief(st)

    async def _open_bridge_on_channel(self, st: IncidentState) -> tuple[str, BridgeSection] | None:
        """Another open incident on this channel whose bridge is live: MIVA is in that Meet right now. A bridge whose
        call ended (an incident left open under Monitor overnight) is never reused: people would join a dead link
        and MIVA would not be there (GKE rehearsal 2026-12-30)."""
        if not st.channel:
            return None
        live = await self._live_meet()
        for other in await self.store.list_recent(200):
            if other.incident_id == st.incident_id or other.channel != st.channel:
                continue
            if other.status == IncidentStatus.CLOSED or other.bridge is None:
                continue
            if other.bridge.status == "ready" and other.bridge.meet_url:
                if live is not False and not _same_meet(live, other.bridge.meet_url):
                    log.info("stale bridge not shared: MIVA is not in it", extra={"with": other.incident_id})
                    continue
                return other.incident_id, other.bridge
        return None

    async def _live_meet(self) -> str | None | bool:
        """The Meet MIVA is in now (None: none, or the voice agent did not answer); False: no voice agent here,
        so there is no way to tell (sharing is then by the incident's bridge state alone)."""
        if self.voice is None or not self.join_bridge:
            return False
        try:
            s = await self.voice.status()
        except Exception:  # noqa: BLE001 - unknown: open a new bridge rather than share a dead one
            log.warning("voice agent status unknown: not sharing a bridge", exc_info=True)
            return None
        active = getattr(s, "active", None)
        return getattr(s, "meet_url", None) if active else None

    async def run(self, incident_id: str, *, share: bool = True) -> BridgeSection:
        """`share`: MIVA opened the incident on its own, so an open bridge on the same channel is used instead of a
        second Meet. False when a person asked for this bridge (confirmed a new issue, or requested one)."""
        st = await self.store.get(incident_id)
        if st is None or st.detection is None:
            raise ValueError(f"incident {incident_id} has no detection yet")
        severity = st.severity.label if st.severity else Severity.SEV2
        team = st.detection.owning_team or self.policy.team_for(st.detection.fault_domain)
        invitees = self.policy.invitees(team, severity)
        shared = await self._open_bridge_on_channel(st) if share else None
        if shared is not None:  # one outage, one bridge: never a second Meet for the same channel
            other, bridge = shared
            section = bridge.model_copy(update={"invitees": invitees})
            await self._put(incident_id, section)
            await self.store.add_timeline(incident_id, NAME, f"sharing the bridge already open for {other}")
            log.info("bridge shared", extra={"with": other})
            return section
        section = BridgeSection(status="creating", invitees=invitees)
        await self._put(incident_id, section)
        log.info("creating bridge", extra={"team": team.value, "severity": severity.value, "invitees": len(invitees)})

        brief = scrubbed(await self._brief(st))
        section = section.model_copy(update={"title": brief.title})
        res = await self.tools.call(
            "meeting_create",
            incident_id,
            {"title": brief.title, "attendees": invitees, "description": f"{brief.impact}\n\n{brief.description}"},
        )
        log.info("meeting_create returned", extra={"ok": res.ok, "status": res.status, "error": res.error})
        if res.status == "pending_approval":
            section = section.model_copy(update={"status": "awaiting_approval"})
            await self._put(incident_id, section)
            await self.store.add_timeline(incident_id, NAME, "bridge waiting for approval")
            return section
        meet_url = res.output.get("meet_url") if res.ok else None
        if not meet_url:
            section = section.model_copy(update={"status": "failed", "error": (res.error or "no Meet link")[:300]})
            await self._put(incident_id, section)
            await self.store.add_timeline(incident_id, NAME, f"bridge failed: {section.error}")
            return section

        log.info("bridge ready", extra={"meet_url": meet_url})
        section = section.model_copy(update={"status": "ready", "meet_url": meet_url})
        await self._put(incident_id, section)
        await self.store.add_timeline(incident_id, NAME, f"bridge created, {len(invitees)} invited")

        if self.join_bridge and self.voice is not None:
            try:
                await self.voice.join(JoinRequest(meet_url=meet_url, incident_id=incident_id, domain_restricted=False))
                section = section.model_copy(update={"miva_joined": True})
                log.info("voice agent asked to join the bridge")
                await self.store.add_timeline(incident_id, NAME, "MIVA joining the bridge")
            except Exception as e:  # noqa: BLE001 - the bridge exists; MIVA not joining is recorded, not fatal
                log.warning("voice agent could not join the bridge", extra={"error": repr(e)[:200]})
                section = section.model_copy(update={"error": f"MIVA could not join: {type(e).__name__}"})
            await self._put(incident_id, section)
        return section
