"""The operations part of MIVA's graph: topology, alarms, incidents and what was decided and done on them.

Shared by the backend's graph repositories (miva_backend/graphstore) and anyone querying the graph. Next to the
knowledge part (knowledge.py); one graph, one `Incident` node per incident (live ones and ingested past tickets).

Topology (loaded from the system of record: the simulator's /inventory/topology in dev), time-versioned:
    (:Channel)-[:HAS_PATH {side, valid_from, valid_to}]->(:Path)-[:INCLUDES {order, valid_from, valid_to}]->(:Component)
    (:Source|:Component)-[:FEEDS {valid_from, valid_to}]->(:Component)    (:Probe)-[:MONITORS {...}]->(:Component)
    valid_to = null: the edge is current. Queries take an `at` time. `scope` (absent = the estate) keeps a second
    topology in the same graph (an integration test) from closing the estate's edges.
Observability:  (:Detector)-[:RAISED]->(:Alarm {episode})-[:ON]->(:Channel)  (:Alarm)-[:SHOWS]->(:Symptom)
                (:Alarm)-[:OBSERVED_BY]->(:Probe)   (:Alarm)-[:PART_OF]->(:Incident)
Incidents:      (:Incident)-[:AFFECTS]->(:Channel)  -[:HAS_SYMPTOM]->(:Symptom)  -[:ORIGINATED_AT]->(:Component)
                -[:IN_DOMAIN]->(:FaultDomain)  -[:HAS_DECISION]->(:Decision {kind: severity|localisation})
                -[:HAS_PLAN]->(:Plan)-[:HAS_STEP]->(:PlanStep)  -[:HAD_ACTION]->(:Action {idempotency_key})
                (:Action)-[:PART_OF_PLAN]->(:PlanStep)  (:Action)-[:TARGETED]->(:Component)
                (:Action)-[:HAS_APPROVAL]->(:Approval)  -[:TRACKED_IN]->(:Ticket)  -[:DISCUSSED_IN]->(:Meeting)
                -[:PRODUCED]->(:Review)   (:Change)-[:ON]->(:Component)   (:Change)-[:PRECEDED]->(:Incident)
Write rules: MERGE on `id` everywhere (idempotent retries); one writer per node type (graphstore module docs).
"""

from __future__ import annotations

TOPOLOGY_LABELS = ("Path", "Probe", "Source", "Distribution", "Host", "Region", "Product", "Vendor")
OBSERVABILITY_LABELS = ("Detector", "AlertRule", "Alarm", "LogPattern")
INCIDENT_LABELS = (
    "RootCause", "FaultDomain", "Change", "Action", "Meeting", "Evidence", "Review", "Decision", "Plan", "PlanStep",
    "Approval",
)  # fmt: skip
KNOWLEDGE_OPS_LABELS = ("Runbook", "RunbookStep", "Tool", "RoutingRule")
PEOPLE_LABELS = ("Person", "Role", "OnCallShift", "Console", "User")
OPS_LABELS = (*TOPOLOGY_LABELS, *OBSERVABILITY_LABELS, *INCIDENT_LABELS, *KNOWLEDGE_OPS_LABELS, *PEOPLE_LABELS)

# entity resolution (ContextBuilder later): names / titles / aliases across the things people talk about
ENTITY_TEXT_LABELS = ("Channel", "Component", "Probe", "Source", "Incident", "Team", "Person")


def operations_statements() -> list[str]:
    """Idempotent constraints + indexes for the operations part (IF NOT EXISTS)."""
    out = [
        f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS FOR (n:{label}) REQUIRE n.id IS UNIQUE"
        for label in OPS_LABELS
    ]
    out += [
        "CREATE FULLTEXT INDEX entity_names IF NOT EXISTS "
        f"FOR (n:{'|'.join(ENTITY_TEXT_LABELS)}) ON EACH [n.name, n.title, n.short_description, n.aliases_text]",
        "CREATE INDEX alarm_started IF NOT EXISTS FOR (n:Alarm) ON (n.started_at)",
        "CREATE INDEX change_at IF NOT EXISTS FOR (n:Change) ON (n.at)",
        "CREATE INDEX incident_live_status IF NOT EXISTS FOR (n:Incident) ON (n.live, n.status)",
        "CREATE INDEX component_channel IF NOT EXISTS FOR (n:Component) ON (n.channel, n.side)",
        "CREATE INDEX action_key IF NOT EXISTS FOR (n:Action) ON (n.idempotency_key)",
        "CREATE CONSTRAINT user_username IF NOT EXISTS FOR (n:User) REQUIRE n.username IS UNIQUE",
    ]
    return out
