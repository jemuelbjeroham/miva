from miva_contracts import Incident, IncidentStatus, Plan, PlanStep


def test_incident_defaults():
    inc = Incident(summary="CH07 side B asset truncated")
    assert inc.id.startswith("INC-")
    assert inc.status == IncidentStatus.DETECTED


def test_plan_roundtrip():
    p = Plan(incident_id="INC-1", hypothesis="h", steps=[PlanStep(n=1, tool="get_asset_status", purpose="check")])
    assert Plan.model_validate_json(p.model_dump_json()) == p
