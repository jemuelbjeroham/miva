from miva_backend.graph import AgentNodes, IncidentGraphState, build_graph
from miva_contracts import Classification, Signal


def _sig():
    return Signal(detector="asset_duration_mismatch", channel="CH07", summary="CH07 side B: asset shorter")


async def test_default_graph_runs_end_to_end_with_placeholders():
    out = await build_graph().ainvoke(IncidentGraphState(signal=_sig()))
    assert out["incident"].channel == "CH07"
    assert out["trail"] == ["open_incident", "voice_announce", "severity", "route", "plan", "execute", "review"]


async def test_sev1_not_fixed_escalates():
    async def sev1(_s):
        return {"severity": Classification(label="SEV1", confidence=0.93, model="jev"), "trail": ["severity"]}

    out = await build_graph(AgentNodes(severity=sev1)).ainvoke(IncidentGraphState(signal=_sig()))
    assert out["trail"][-2:] == ["escalate", "review"]


async def test_sev1_fixed_by_executor_skips_escalation():
    async def sev1(_s):
        return {"severity": Classification(label="SEV1", confidence=0.9, model="jev"), "trail": ["severity"]}

    async def fixed(_s):
        return {"executed": True, "trail": ["execute"]}

    out = await build_graph(AgentNodes(severity=sev1, execute=fixed)).ainvoke(IncidentGraphState(signal=_sig()))
    assert "escalate" not in out["trail"]


async def test_voice_node_is_swappable_so_agents_run_standalone_or_wired():
    calls = []

    async def voice(s):
        calls.append(s.incident.id)
        return {"trail": ["voice_announce"]}

    await build_graph(AgentNodes(voice_announce=voice)).ainvoke(IncidentGraphState(signal=_sig()))
    assert len(calls) == 1 and calls[0].startswith("INC-")
