"""Action log: what people asked MIVA to do outside the plan, put on the incident it was for (code only, no model).

MIVA on the SRE console or on a bridge runs an action a person asked for ("restart the encoder on CH-07") after a
person approved it on the console. The MCP server then posts it here (`POST /incidents/actions`): the incident is
the bridge's (its id is the hint) or, from a console seat, the channel's open incident. It lands in the incident's
`actions` section, the timeline and MIVA's activity feed, so the close card, the ticket and the learning loop
know what fixed it. Who approved comes from the approval (the transport), never from a model.
"""

from __future__ import annotations

from miva_contracts import IncidentStatus
from miva_contracts.console import ActionRecord, ActionRecorded
from miva_contracts.incident import ActionsSection, ManualAction
from miva_observability import bind_context, get_logger

from ..activity.feed import Activity, NullActivity
from ..state.store import StateStore

log = get_logger(__name__)
NAME = "action_log"
CONSOLE = {"sre": "SRE console", "meeting": "bridge"}


class ActionLog:
    def __init__(self, store: StateStore, activity: Activity | None = None) -> None:
        self.store, self.activity = store, activity or NullActivity()

    async def _incident(self, rec: ActionRecord) -> str | None:
        st = await self.store.get(rec.incident_hint) if rec.incident_hint.startswith("INC-") else None
        if st is not None and st.status != IncidentStatus.CLOSED:
            return st.incident_id
        channel = rec.args.get("channel")
        return await self.store.find_open_on_channel(channel) if isinstance(channel, str) else None

    async def record(self, rec: ActionRecord) -> ActionRecorded:
        iid = await self._incident(rec)
        if iid is None:
            log.info("action not on an incident: no open incident for it", extra={"tool": rec.tool})
            return ActionRecorded(incident_id=None, recorded=False)
        with bind_context(incident_id=iid):
            st = await self.store.get(iid)
            items = list(st.actions.items) if st and st.actions else []
            a = ManualAction(tool=rec.tool, args=rec.args, agent=rec.agent, approved_by=rec.approved_by, ok=rec.ok,
                             result=rec.result)  # fmt: skip
            items.append(a)
            await self.store.put_section(iid, "actions", ActionsSection(items=items[-50:]), writer=NAME)
            where = CONSOLE.get(rec.agent, rec.agent)
            what = a.target()
            by = f", approved by {rec.approved_by}" if rec.approved_by else ""
            await self.store.add_timeline(iid, NAME, f"{rec.tool} {what} asked on the {where}{by}")
            await self.activity.note(
                iid, "voice_agent", f"{rec.tool} {what}: {'done' if rec.ok else 'failed'} (asked on the {where}"
                + (f", approved by {rec.approved_by})" if rec.approved_by else ")"),
                outcome="ok" if rec.ok else "failed", tool=rec.tool, detail=rec.result,
            )  # fmt: skip
            log.info("action recorded on the incident", extra={"tool": rec.tool, "agent": rec.agent, "ok": rec.ok})
        return ActionRecorded(incident_id=iid, recorded=True)
