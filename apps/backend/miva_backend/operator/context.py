"""What MIVA is told about the channels the operator is looking at (GET /operator/voice-context), and the recent
log lines for one channel (GET /channels/{channel}/logs). Read-only, from the live state and the detector window.
Summaries and log messages are UNTRUSTED: the voice agent fences them before a model sees them."""

from __future__ import annotations

from miva_contracts.operator import ChannelFacts, ChannelLogs, IncidentBrief, OperatorVoiceContext
from miva_observability import get_logger

from ..ingest.window import EventWindow
from ..state.brief import progress
from ..state.store import StateStore
from .lookup import open_incidents

log = get_logger(__name__)
HEALTH_SYSTEMS = ("source", "playout", "frame_sync", "audio", "encoder", "probe")


class OperatorContext:
    def __init__(self, store: StateStore, window: EventWindow, *, max_lines: int = 60) -> None:
        self.store, self.window, self.max_lines = store, window, max_lines

    def _health(self, channel: str) -> list[str]:
        out = []
        for system in HEALTH_SYSTEMS:
            for e in sorted(self.window.last_events(system, channel), key=lambda e: e.side or ""):
                status = e.attrs.get("health") or e.level.lower()
                out.append(f"{system}{' ' + e.side.value if e.side else ''} {status} at {e.ts:%H:%M:%S}")
        return out

    async def voice_context(self, channels: list[str]) -> OperatorVoiceContext:
        facts = []
        for ch in channels[:16]:
            incs = await open_incidents(self.store, ch)
            facts.append(
                ChannelFacts(
                    channel=ch,
                    open_incidents=[
                        IncidentBrief(
                            incident_id=s.incident_id,
                            severity=s.severity.label if s.severity else None,
                            status=s.status.value,
                            summary=s.summary[:300],
                            ticket_id=s.ticket.ticket_id if s.ticket else None,
                            bridge_url=s.bridge.meet_url if s.bridge else None,
                            opened_at=s.opened_at,
                            progress=progress(s),
                            findings=_findings(s)[0],
                            not_found=_findings(s)[1],
                        )
                        for s in incs[:5]
                    ],
                    health=self._health(ch),
                )
            )
        log.info(
            "voice context built",
            extra={"channels": len(facts), "incidents": sum(len(f.open_incidents) for f in facts)},
        )
        return OperatorVoiceContext(channels=facts)

    def channel_logs(self, channel: str, minutes: float, limit: int) -> ChannelLogs:
        lines = self.window.events(channel, since_s=minutes * 60)[-min(limit, self.max_lines) :]
        log.info("channel logs read", extra={"channel": channel, "lines": len(lines), "minutes": minutes})
        return ChannelLogs(channel=channel, minutes=minutes, lines=lines)


def _findings(s) -> tuple[list[str], list[str]]:
    """No plan on the incident (not enough supporting documents): what MIVA found, and what it could not find."""
    ts = s.troubleshooting
    if ts is None or ts.status != "findings" or ts.findings is None:
        return [], []
    return list(ts.findings.findings)[:5], list(ts.findings.not_found)[:4]
