"""The learning loop's graph side: a closed, reviewed incident -> known issue (link) or new issue (learn).

    record ─▶ learned before (re-closed)?            ─▶ re-ingest it                        (decision "updated")
           ─▶ same issue as a learned incident?      ─▶ that incident AFFECTS this channel too; this incident is a
              (same system fixed + rule or symptom;      RECURRENCE_OF it; nothing re-embedded (decision "known")
               the channel never counts)
           ─▶ otherwise                              ─▶ the incident pipeline: facts to the graph (Incident, Channel,
                                                        Symptom, System, Ticket, Team, Component), the description
                                                        chunked + embedded and tied to the Incident (decision "new")
Code only, no model: `miva_contracts.knowledge.same_issue` decides, as it does for the troubleshooting agent.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from miva_contracts.knowledge import IncidentRecord, LearningOutcome
from miva_observability import bind_context, get_logger

from .pipelines.incidents import IncidentPipeline
from .store import KnowledgeStore

log = get_logger(__name__)


def facts(r: IncidentRecord) -> dict[str, str]:
    """What the learning loop extracts from the incident (structured fields, shown on the activity feed)."""
    out = {
        "channel": r.channel and (f"{r.channel} side {r.side}" if r.side else r.channel),
        "system": ", ".join(r.systems),
        "symptoms": ", ".join(s.replace("_", " ") for s in r.symptoms),
        "ticket": r.ticket_key,
        "rule": r.rule_id,
        "severity": r.severity,
        "team": r.owning_team,
        "fix": (r.resolution or "")[:160],
    }
    return {k: v for k, v in out.items() if v}


def graph_lines(r: IncidentRecord, chunks: int) -> list[str]:
    lines = [f"Incident {r.incident_id}"]
    lines += [f"Channel {r.channel} (AFFECTS)"] if r.channel else []
    lines += [f"Symptom {s} (HAS_SYMPTOM)" for s in r.symptoms]
    lines += [f"System {s} (INVOLVES)" for s in r.systems]
    lines += [f"Ticket {r.ticket_key} (TRACKED_IN)"] if r.ticket_key else []
    lines += [f"Team {r.owning_team} (OWNED_BY)"] if r.owning_team else []
    if r.channel and r.side and len(r.systems) == 1 and r.systems[0] != "link":
        lines.append(f"Component {r.systems[0]}-{r.channel.lower().replace('-', '')}-{r.side.lower()} (ORIGINATED_AT)")
    lines += [f"{len(r.work_notes)} work notes (NOTE_ON)"] if r.work_notes else []
    lines.append(f"{chunks} chunks embedded (CHUNK_OF the Incident)")
    return lines


class Learner:
    def __init__(
        self,
        store: KnowledgeStore,
        incidents: IncidentPipeline,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.store, self.incidents, self.clock = store, incidents, clock

    async def learn(self, r: IncidentRecord) -> LearningOutcome:
        with bind_context(incident_id=r.incident_id):
            found = facts(r)
            if await self.store.source_hash("incident", r.incident_id) is not None:
                run = await self.incidents.ingest([r], trigger="learning_loop")
                n = sum(run.chunks.values())
                log.info("learning loop: re-closed incident updated", extra={"chunks": n})
                return LearningOutcome(incident_id=r.incident_id, decision="updated", facts=found,
                                       graph=graph_lines(r, n), chunks=n, run=run)  # fmt: skip
            known = await self.store.same_issue(r.systems, r.symptoms, r.rule_id, exclude=r.incident_id)
            if known is not None:
                await self.store.link_recurrence(
                    known.incident_id, r.incident_id, r.channel, r.ticket_key, self.clock()
                )
                again = r.channel in known.channels
                if r.channel and not again:
                    known.channels = sorted({*known.channels, r.channel})
                known.occurrences += 1
                graph = [f"{known.incident_id} AFFECTS Channel {r.channel}" + (" (already)" if again else "")]
                graph += [f"{r.incident_id} RECURRENCE_OF {known.incident_id}"]
                graph += [f"{r.incident_id} TRACKED_IN Ticket {r.ticket_key}"] if r.ticket_key else []
                log.info("learning loop: known issue", extra={"same_as": known.incident_id, "channel": r.channel})
                return LearningOutcome(
                    incident_id=r.incident_id, decision="known", same_as=known,
                    channel_linked=r.channel if not again else None, facts=found, graph=graph,
                )  # fmt: skip
            run = await self.incidents.ingest([r], trigger="learning_loop")
            n = sum(run.chunks.values())
            log.info("learning loop: new issue learned", extra={"chunks": n, "status": run.status})
            return LearningOutcome(incident_id=r.incident_id, decision="new", facts=found, graph=graph_lines(r, n),
                                   chunks=n, run=run)  # fmt: skip
