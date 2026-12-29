"""Neo4j incident history: one `Incident` node per incident (the same node knowledge ingestion later adds chunks and
work notes to), every section kept as JSON on it (`s_<section>`: enough to rebuild the live state), and the parts
worth querying projected as nodes and relations (miva_graph/operations.py):

    detection    -> (i)-[:AFFECTS]->(Channel)  (i)-[:IN_DOMAIN]->(FaultDomain)  (Detector)-[:DETECTED]->(i)
    situation    -> (i)-[:HAS_DECISION]->(Decision {kind: localisation, model: rule})
                    (i)-[:ORIGINATED_AT]->(Component)  (i)-[:HAS_SYMPTOM]->(Symptom)  (Change)-[:PRECEDED]->(i)
    severity     -> (i)-[:HAS_DECISION]->(Decision {kind: severity, label, model: jev|gemini|rule, row})
    troubleshooting -> (i)-[:HAS_PLAN]->(Plan {revision, status: ready|findings|failed})-[:HAS_STEP]->(PlanStep)
    execution    -> (i)-[:HAD_ACTION]->(Action {idempotency_key, tool, args_json, status})-[:PART_OF_PLAN]->(PlanStep)
                    (Action)-[:TARGETED]->(Component)  (Action)-[:HAS_APPROVAL]->(Approval {approved})
    ticket       -> (i)-[:TRACKED_IN]->(Ticket)     bridge -> (i)-[:DISCUSSED_IN]->(Meeting)
    meeting_summary -> (i)-[:PRODUCED]->(Review)    closure -> i.closed_at, i.closed_by, i.status = closed
Every write MERGEs on `id` (idempotent; a retried write lands on the same nodes). Labels and relationship types are
fixed strings; every value is a parameter.
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

from miva_contracts import IncidentStatus, TimelineEntry
from miva_contracts.incident import SECTION_MODELS, AgentRun, ExecutionSection, IncidentState
from miva_graph.client import GraphClient
from miva_observability import get_logger
from neo4j import AsyncManagedTransaction
from pydantic import BaseModel

log = get_logger(__name__)
ACTION_STEP = ("running", "waiting_approval", "done", "unexpected", "failed", "rejected", "expired", "denied")


def _native(v: Any) -> Any:
    return v.to_native() if hasattr(v, "to_native") else v


def action_key(incident_id: str, revision: int, n: int, tool: str) -> str:
    """The Action's idempotency key: one per (incident, plan revision, step, tool)."""
    return f"{incident_id}:plan{revision}:step{n}:{tool}"


def targets(args: dict) -> list[str]:
    """Topology ids an action acts on (code-built from its arguments: channel + system -> both sides)."""
    ch, sysname = args.get("channel"), args.get("system")
    if not isinstance(ch, str) or not isinstance(sysname, str):
        return []
    base = f"{sysname}-{ch.lower().replace('-', '')}"
    side = args.get("side")
    return [f"{base}-{side.lower()}"] if isinstance(side, str) else [f"{base}-a", f"{base}-b"]


class Neo4jIncidentHistory:
    name = "neo4j"

    def __init__(self, graph: GraphClient, *, access_level: str = "operations") -> None:
        self.g, self.access_level = graph, access_level

    # ------------------------------------------------------------------ writes
    async def opened(self, st: IncidentState) -> None:
        det = st.detection
        props = {
            "live": True, "status": st.status.value, "opened_at": st.opened_at, "updated_at": st.updated_at,
            "version": st.version, "channel": st.channel, "summary": st.summary, "title": st.summary[:200],
            "short_description": st.summary[:300], "access_level": self.access_level, "source": "miva",
            "rule_id": det.rule_id if det else None,
            "fault_domain": det.fault_domain.value if det and det.fault_domain else None,
        }  # fmt: skip

        async def tx(t: AsyncManagedTransaction) -> None:
            await t.run(
                "MERGE (i:Incident {id: $id}) SET i += $props, i.placeholder = false",
                id=st.incident_id, props={k: v for k, v in props.items() if v is not None},
            )  # fmt: skip
            for name in SECTION_MODELS:
                value = getattr(st, name)
                if value is not None:
                    await self._section(t, st.incident_id, name, value, st.updated_at)

        await self._write(tx, st.incident_id, "opened")

    async def section(self, incident_id: str, section: str, value: BaseModel, at: datetime) -> None:
        async def tx(t: AsyncManagedTransaction) -> None:
            await self._section(t, incident_id, section, value, at)

        await self._write(tx, incident_id, section)

    async def status(self, incident_id: str, status: IncidentStatus, at: datetime) -> None:
        async def tx(t: AsyncManagedTransaction) -> None:
            await t.run(
                "MATCH (i:Incident {id: $id}) SET i.status = $s, i.updated_at = $at, i += $stamp",
                id=incident_id, s=status.value, at=at, stamp={f"{status.value}_at": at},
            )  # fmt: skip

        await self._write(tx, incident_id, f"status:{status.value}")

    async def snapshot(self, st: IncidentState) -> None:
        """Milestone: the whole state, timeline and agent runs included (they are Redis-only in between)."""

        async def tx(t: AsyncManagedTransaction) -> None:
            await t.run(
                "MERGE (i:Incident {id: $id}) SET i.status = $s, i.version = $v, i.updated_at = $u, "
                "i.timeline_json = $tl, i.agents_json = $ag, i.live = true",
                id=st.incident_id, s=st.status.value, v=st.version, u=st.updated_at,
                tl=json.dumps([e.model_dump(mode="json") for e in st.timeline]),
                ag=json.dumps({k: r.model_dump(mode="json") for k, r in st.agents.items()}),
            )  # fmt: skip
            for name in SECTION_MODELS:
                value = getattr(st, name)
                if value is not None:
                    await self._section(t, st.incident_id, name, value, st.updated_at)

        await self._write(tx, st.incident_id, "snapshot")

    async def _write(self, fn, incident_id: str, what: str) -> None:
        t0 = time.perf_counter()
        await self.g.write(fn)
        log.debug("incident history written", extra={"incident_id": incident_id, "what": what, "ms": _ms(t0)})

    # ------------------------------------------------------------------ projection
    async def _section(self, t: AsyncManagedTransaction, iid: str, section: str, value: BaseModel, at: datetime):
        q = "MATCH (i:Incident {id: $id}) "
        await t.run(q + "SET i += $props, i.updated_at = $at", id=iid, props={f"s_{section}": value.model_dump_json()},
                    at=at)  # fmt: skip
        v: Any = value
        if section == "detection":
            await t.run(
                q + "MERGE (d:Detector {id: $rule}) MERGE (d)-[:DETECTED]->(i) "
                "WITH i FOREACH (ch IN $channels | MERGE (c:Channel {id: ch}) MERGE (i)-[:AFFECTS]->(c)) "
                "FOREACH (fd IN $domains | MERGE (f:FaultDomain {id: fd}) MERGE (i)-[:IN_DOMAIN]->(f))",
                id=iid, rule=v.rule_id, channels=[v.signal.channel] if v.signal.channel else [],
                domains=[v.fault_domain.value] if v.fault_domain else [],
            )  # fmt: skip
        elif section == "situation":
            await t.run(
                q + "MERGE (d:Decision {id: $id + ':localisation'}) SET d.kind = 'localisation', d.model = 'rule', "
                "d.label = $label, d.confidence = $conf, d.confident = $sure, d.rules = $rules, d.at = $at "
                "MERGE (i)-[:HAS_DECISION]->(d) "
                "WITH i FOREACH (c IN $comp | MERGE (x:Component {id: c}) MERGE (i)-[:ORIGINATED_AT]->(x)) "
                "FOREACH (s IN $symptoms | MERGE (y:Symptom {id: s}) MERGE (i)-[:HAS_SYMPTOM]->(y)) "
                "FOREACH (fd IN $domains | MERGE (f:FaultDomain {id: fd}) MERGE (i)-[:IN_DOMAIN]->(f)) "
                "FOREACH (ch IN $channels | MERGE (c:Channel {id: ch}) MERGE (i)-[:AFFECTS]->(c)) "
                "FOREACH (cid IN $changes | MERGE (g:Change {id: cid}) MERGE (g)-[:PRECEDED]->(i))",
                id=iid, label=v.fault_domain.value if v.fault_domain else v.status, conf=v.confidence,
                sure=v.confident, rules=v.matched_rule_ids, at=at,
                comp=[v.suspected_component] if v.suspected_component else [], symptoms=v.symptoms,
                domains=[v.fault_domain.value] if v.fault_domain else [], channels=v.affected_channels,
                changes=[c.split(" ", 1)[0] for c in v.recent_changes],
            )  # fmt: skip
        elif section == "severity":
            await t.run(
                q + "SET i.severity = $label MERGE (d:Decision {id: $id + ':severity'}) SET d.kind = 'severity', "
                "d.label = $label, d.model = $model, d.row = $row, d.needs_review = $review, d.at = $at "
                "MERGE (i)-[:HAS_DECISION]->(d)",
                id=iid, label=v.label.value, model={"rule_floor": "rule"}.get(v.source, v.source), row=v.row,
                review=v.needs_review, at=at,
            )  # fmt: skip
        elif section == "troubleshooting":
            plan = v.plan
            pid = f"{iid}:plan:{v.revision}"
            await t.run(
                q + "MERGE (p:Plan {id: $pid}) SET p.revision = $rev, p.status = $status, p.summary = $summary, "
                "p.confidence = $conf, p.citations = $cites, p.findings_json = $findings, p.created_at = "
                "coalesce(p.created_at, $at), p.updated_at = $at MERGE (i)-[:HAS_PLAN]->(p) "
                "WITH p UNWIND $steps AS s MERGE (ps:PlanStep {id: $pid + ':' + toString(s.n)}) "
                "SET ps.n = s.n, ps.action = s.action, ps.tool = s.tool, ps.status = coalesce(ps.status, 'planned') "
                "MERGE (p)-[:HAS_STEP]->(ps)",
                id=iid, pid=pid, rev=v.revision, status=v.status, at=at,
                summary=(plan.summary if plan else (v.findings.summary if v.findings else None)),
                conf=plan.confidence if plan else None, cites=list(plan.citations) if plan else [],
                findings=v.findings.model_dump_json() if v.findings else None,
                steps=[{"n": s.n, "action": s.action, "tool": s.tool} for s in (plan.steps if plan else [])],
            )  # fmt: skip
        elif section == "execution":
            await self._actions(t, iid, v, at)
        elif section == "ticket":
            await t.run(
                q + "MERGE (k:Ticket {id: $tid}) SET k.system = $sys MERGE (i)-[:TRACKED_IN]->(k)",
                id=iid, tid=v.ticket_id, sys=v.system,
            )  # fmt: skip
        elif section == "bridge" and getattr(v, "meet_url", None):
            await t.run(
                q + "MERGE (m:Meeting {id: $mid}) SET m.platform = 'meet', m.uri = $mid, m.status = $st "
                "MERGE (i)-[:DISCUSSED_IN]->(m)",
                id=iid, mid=v.meet_url, st=v.status,
            )  # fmt: skip
        elif section == "meeting_summary":
            await t.run(
                q + "MERGE (r:Review {id: $id + ':review'}) SET r.status = $st, r.at = $at MERGE (i)-[:PRODUCED]->(r)",
                id=iid, st=v.status, at=at,
            )  # fmt: skip
        elif section == "closure":
            await t.run(
                q + "SET i.status = 'closed', i.closed_at = $c, i.closed_by = $by, i.resolution_note = $note",
                id=iid, c=v.closed_at, by=v.closed_by, note=v.resolution_note,
            )  # fmt: skip

    async def _actions(self, t: AsyncManagedTransaction, iid: str, ex: ExecutionSection, at: datetime) -> None:
        pid = f"{iid}:plan:{ex.plan_revision}"
        rows = []
        for r in ex.steps:
            row: dict[str, Any] = {"n": r.n, "status": r.status, "action": None}
            if r.tool and r.status in ACTION_STEP:
                rows_args = {k: v for k, v in r.args.items() if v is not None}
                row["action"] = {
                    "id": action_key(iid, ex.plan_revision, r.n, r.tool), "tool": r.tool, "tier": r.tier,
                    "args_json": json.dumps(rows_args, default=str), "status": r.status,
                    "result_summary": (r.observation or r.error or (r.output or ""))[:300] or None,
                    "at": r.started_at or at, "finished_at": r.finished_at, "targets": targets(rows_args),
                    "approval": r.approval_token, "decided_by": r.decided_by,
                    "approved": None if r.status in ("waiting_approval", "running") or not r.approval_token
                    else r.status not in ("rejected", "expired"),
                }  # fmt: skip
            rows.append(row)
        await t.run(
            "MATCH (i:Incident {id: $id}) UNWIND $rows AS r "
            "MERGE (ps:PlanStep {id: $pid + ':' + toString(r.n)}) SET ps.status = r.status "
            "WITH i, ps, r WHERE r.action IS NOT NULL "
            "MERGE (a:Action {id: r.action.id}) SET a.idempotency_key = r.action.id, a.tool = r.action.tool, "
            "a.tier = r.action.tier, a.args_json = r.action.args_json, a.status = r.action.status, "
            "a.result_summary = r.action.result_summary, a.at = r.action.at, a.finished_at = r.action.finished_at "
            "MERGE (i)-[:HAD_ACTION]->(a) MERGE (a)-[:PART_OF_PLAN]->(ps) "
            "FOREACH (c IN r.action.targets | MERGE (x:Component {id: c}) MERGE (a)-[:TARGETED]->(x)) "
            "FOREACH (_ IN CASE WHEN r.action.approval IS NULL THEN [] ELSE [1] END | "
            "  MERGE (ap:Approval {id: r.action.approval}) SET ap.approved = r.action.approved, ap.at = $at, "
            "  ap.decided_by = r.action.decided_by MERGE (a)-[:HAS_APPROVAL]->(ap)) "
            "WITH i, r WHERE r.action IS NOT NULL AND r.action.decided_by IS NOT NULL "
            "OPTIONAL MATCH (p:User) WHERE r.action.decided_by ENDS WITH '(' + p.username + ')' "
            "FOREACH (_ IN CASE WHEN p IS NULL THEN [] ELSE [1] END | "
            "  MERGE (ap2:Approval {id: r.action.approval}) MERGE (ap2)-[:APPROVED_BY]->(p))",
            id=iid, pid=pid, rows=rows, at=at,
        )  # fmt: skip

    # ------------------------------------------------------------------ reads (recovery)
    async def _states(self, where: str, params: dict) -> list[IncidentState]:
        keys = ", ".join(f"s_{s}: i.s_{s}" for s in SECTION_MODELS)
        rows = await self.g.read(
            f"MATCH (i:Incident) WHERE {where} RETURN i {{.id, .version, .opened_at, .updated_at, .status, "
            f".channel, .summary, .timeline_json, .agents_json, {keys}}} AS i ORDER BY i.opened_at",
            params,
        )
        out = []
        for r in rows:
            i = {k: _native(v) for k, v in r["i"].items()}
            try:
                out.append(_rebuild(i))
            except Exception:  # noqa: BLE001 - one bad record must not stop recovery
                log.warning("incident could not be rebuilt from the graph", extra={"incident_id": i.get("id")})
        return out

    async def open_states(self) -> list[IncidentState]:
        return await self._states("i.live = true AND i.status <> 'closed'", {})

    async def get(self, incident_id: str) -> IncidentState | None:
        found = await self._states("i.id = $id AND i.live = true", {"id": incident_id})
        return found[0] if found else None

    async def aclose(self) -> None:
        return None  # the graph client belongs to the composition root (shared), which closes it


def _rebuild(i: dict[str, Any]) -> IncidentState:
    sections = {s: m.model_validate_json(i[f"s_{s}"]) for s, m in SECTION_MODELS.items() if i.get(f"s_{s}")}
    timeline = [TimelineEntry.model_validate(e) for e in json.loads(i.get("timeline_json") or "[]")]
    agents = {k: AgentRun.model_validate(a) for k, a in json.loads(i.get("agents_json") or "{}").items()}
    return IncidentState(
        incident_id=i["id"], version=int(i.get("version") or 1), opened_at=i["opened_at"],
        updated_at=i.get("updated_at") or i["opened_at"], status=IncidentStatus(i["status"]), channel=i.get("channel"),
        summary=i.get("summary") or "", timeline=timeline, agents=agents, **sections,
    )  # fmt: skip


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
