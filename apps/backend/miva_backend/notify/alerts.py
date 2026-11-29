"""Alert notifier: tells the SRE console an incident needs people now.

critical (SEV1): red glow at the page corners + repeating sound until acknowledged.
warning (SEV2): amber glow, no sound. Level comes from policies/severity.yaml via the controller.
Writes only the `alert` section; who acknowledged comes from the transport (session), never a model.
"""

from __future__ import annotations

from datetime import UTC, datetime

from miva_contracts.console import AlertEvent
from miva_contracts.incident import AlertSection
from miva_observability import get_logger

from ..events.bus import EventBus
from ..orchestrator.policy import AlertLevel
from ..state.store import StateStore

NAME = "alert_notifier"
log = get_logger(__name__)


class AlertNotifier:
    name = NAME

    def __init__(self, store: StateStore, bus: EventBus) -> None:
        self.store, self.bus = store, bus

    async def run(self, incident_id: str, level: AlertLevel) -> AlertSection:
        st = await self.store.get(incident_id)
        if st is None or st.severity is None:
            raise ValueError(f"incident {incident_id} is not classified")
        section = AlertSection(level=level, sound=level == "critical")
        await self.store.put_section(incident_id, "alert", section, writer=NAME)
        self.bus.publish(
            AlertEvent(
                type="alert",
                incident_id=incident_id,
                level=level,
                severity=st.severity.label,
                channel=st.channel,
                summary=st.summary,
                sound=section.sound,
                ts=section.sent_at,
            )
        )
        await self.store.add_timeline(incident_id, NAME, f"{level} alert sent to the SRE console")
        log.info("alert sent", extra={"level": level, "severity": st.severity.label.value, "sound": section.sound})
        return section

    async def acknowledge(self, incident_id: str, who: str) -> AlertSection:
        st = await self.store.get(incident_id)
        if st is None or st.alert is None:
            raise KeyError(incident_id)
        if st.alert.acknowledged_at is not None:
            log.info("alert already acknowledged", extra={"incident_id": incident_id})
            return st.alert
        section = st.alert.model_copy(update={"acknowledged_by": who, "acknowledged_at": datetime.now(UTC)})
        await self.store.put_section(incident_id, "alert", section, writer=NAME)
        await self.store.add_timeline(incident_id, NAME, f"alert acknowledged by {who}")
        log.info("alert acknowledged", extra={"incident_id": incident_id, "by": who})
        return section
