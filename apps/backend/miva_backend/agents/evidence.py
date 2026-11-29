"""Evidence for the troubleshooting agent, gathered by code (no model chooses what to read):
recent channel logs from the detector window, approved runbooks, and similar past incidents from the archive.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from miva_contracts import LogEvent
from miva_contracts.incident import IncidentState
from miva_observability import get_logger

from ..ingest.window import EventWindow
from ..rag.store import KnowledgeBase, KnowledgeDoc
from ..state.archive import IncidentArchive

log = get_logger(__name__)


@dataclass
class Evidence:
    logs: list[LogEvent] = field(default_factory=list)
    runbooks: list[KnowledgeDoc] = field(default_factory=list)
    past: list[IncidentState] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return {"logs": len(self.logs), "runbooks": len(self.runbooks), "past_incidents": len(self.past)}


class EvidenceGatherer:
    def __init__(
        self,
        window: EventWindow,
        knowledge: KnowledgeBase,
        archive: IncidentArchive,
        *,
        log_lines: int = 60,
        knowledge_k: int = 3,
        past_k: int = 3,
    ) -> None:
        self.window, self.knowledge, self.archive = window, knowledge, archive
        self.log_lines, self.knowledge_k, self.past_k = log_lines, knowledge_k, past_k

    async def gather(self, state: IncidentState) -> Evidence:
        det = state.detection
        rule_id = det.rule_id if det else None
        domain = det.fault_domain.value if det and det.fault_domain else None
        logs = self.window.recent(state.channel, self.log_lines)
        # Most informative first: anything not INFO, then the newest healthy lines for contrast.
        logs = [e for e in logs if e.level != "INFO"][-self.log_lines // 2 :] + [e for e in logs if e.level == "INFO"][
            -self.log_lines // 2 :
        ]
        logs.sort(key=lambda e: e.ts)
        runbooks = await self.knowledge.search(
            f"{state.summary} {det.signal.facts.get('rule_description', '') if det else ''}",
            rule_id=rule_id,
            fault_domain=domain,
            k=self.knowledge_k,
        )
        past = (
            await self.archive.similar(rule_id, state.channel, exclude=state.incident_id, limit=self.past_k)
            if rule_id
            else []
        )
        ev = Evidence(logs=logs, runbooks=runbooks, past=past)
        log.info(
            "evidence gathered",
            extra={**ev.counts(), "runbook_ids": [d.id for d in runbooks], "past_ids": [p.incident_id for p in past]},
        )
        return ev
