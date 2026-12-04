"""The context engine: the live picture is kept ready, and each reply gets only the sections its audience may have
and needs (always / on screen / mentioned / focus), within budget.

Found in the live run: the SRE dashboard showed three open incidents and the SRE console's MIVA said there were
none, because it was only given facts for the channels on the console's screen and the SRE console sends none.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from miva_backend.console.overview import SreOverview
from miva_backend.context.engine import ContextEngine, named_channels, named_incidents
from miva_backend.context.profiles import ContextProfile, load_profiles
from miva_backend.main import create_app
from miva_config.config import REPO_ROOT, ContextSettings
from miva_contracts import IncidentStatus
from miva_contracts.context import ContextRequest, ContextView

from .test_sre_overview import NOW, Log, Store, approval, inc, item

PROFILES = load_profiles(REPO_ROOT / "policies")


class DetailStore(Store):
    async def get(self, incident_id):
        return next((s for s in self.states if s.incident_id == incident_id), None)


def engine(states=(), items=(), profiles=PROFILES, clock=lambda: NOW, **cfg) -> ContextEngine:
    store = DetailStore(list(states))
    ov = SreOverview(store, Log(list(items)), waiting=lambda t: True, sources=lambda: [], clock=clock)
    return ContextEngine(ov, profiles, ContextSettings(**cfg), store=store, clock=clock)


THREE_OPEN = [
    inc("INC-1", IncidentStatus.TRIAGED, 10, channel="CH-01"),
    inc("INC-2", IncidentStatus.EXECUTING, 20, channel="CH-04"),
    inc("INC-3", IncidentStatus.TRIAGED, 30, channel="CH-07"),
    inc("INC-0", IncidentStatus.CLOSED, 90, channel="CH-02"),
]


def names(pack):
    return {s.name: s.reason for s in pack.sections}


async def test_the_sre_agent_always_knows_every_open_incident_even_with_nothing_on_screen():
    pack = await engine(THREE_OPEN).pack(ContextRequest(audience="sre_console", query="any active incidents?"))
    got = names(pack)
    assert got["summary"] == "always" and got["incidents"] == "always"
    text = next(s.text for s in pack.sections if s.name == "incidents")
    assert all(i in text for i in ("INC-1", "INC-2", "INC-3")) and "INC-0" not in text
    assert "Open incidents: 3" in next(s.text for s in pack.sections if s.name == "summary")


async def test_widgets_on_screen_and_words_in_the_message_insert_their_sections():
    e = engine(THREE_OPEN, items=[item("A1", "pending_approval", approval=approval("tok", 60))])
    bare = names(await e.pack(ContextRequest(audience="sre_console", query="hello")))
    assert "approvals" not in bare and "kpis" not in bare  # not needed: not inserted
    seen = names(await e.pack(ContextRequest(audience="sre_console", view=ContextView(widgets=["kpis", "approvals"]))))
    assert seen["kpis"] == "on_screen" and seen["approvals"] == "on_screen"
    asked = names(await e.pack(ContextRequest(audience="sre_console", query="Anything waiting for approval?")))
    assert asked["approvals"] == "mentioned"


async def test_named_incidents_and_channels_get_their_detail():
    pack = await engine(THREE_OPEN).pack(
        ContextRequest(audience="sre_console", query="what is MIVA doing on inc-2, and is channel 7 ok?")
    )
    got = names(pack)
    assert got["incident:INC-2"] == "focus"
    assert '"incident_id": "INC-2"' in next(s.text for s in pack.sections if s.name == "incident:INC-2")
    assert named_channels("ch 7, CH-04 and channel 12") == ["CH-07", "CH-04", "CH-12"]
    assert named_incidents("INC-ab12 and inc-AB12") == ["INC-AB12"]


async def test_the_operator_agent_never_gets_what_its_audience_is_not_allowed():
    e = engine(THREE_OPEN, items=[item("A1", "pending_approval", approval=approval("tok", 60))])
    pack = await e.pack(ContextRequest(audience="operator_console", view=ContextView(widgets=["approvals", "kpis"]),
                                       query="any approvals or kpis or activity?"))  # fmt: skip
    got = names(pack)
    assert "approvals" not in got and "kpis" not in got and "activity" not in got
    assert {"summary", "incidents"} <= set(got)


async def test_the_budget_drops_lower_priority_sections_and_names_them():
    tight = {"sre_console": ContextProfile(allowed=["summary", "incidents", "kpis", "activity"],
                                           always=["summary", "incidents"],
                                           on_screen={"kpis": ["kpis"], "activity": ["activity"]},
                                           budget_chars=500)}  # fmt: skip
    many = [inc(f"INC-{i}", IncidentStatus.TRIAGED, i) for i in range(20)]
    pack = await engine(many, profiles=tight).pack(
        ContextRequest(audience="sre_console", view=ContextView(widgets=["kpis", "activity"]))
    )
    got = names(pack)
    assert {"summary", "incidents"} <= set(got)  # "always" is never dropped
    assert "kpis" in pack.available and "activity" in pack.available


async def test_the_picture_is_kept_ready_and_rebuilt_when_stale():
    t = [NOW]
    states = list(THREE_OPEN)
    e = engine(states, clock=lambda: t[0], max_age_s=5)
    first = await e.picture()
    states.append(inc("INC-4", IncidentStatus.TRIAGED, 1))
    e.overview.store.states = states
    assert (await e.picture()) is first  # fresh: reused
    t[0] = NOW + timedelta(seconds=6)
    assert (await e.picture()).snapshot.kpis.open_incidents == 4


def test_an_unknown_section_in_the_policy_is_refused(tmp_path):
    (tmp_path / "context_profiles.yaml").write_text("sre_console:\n  allowed: [summary, secrets]\n")
    with pytest.raises(ValueError, match="secrets"):
        load_profiles(tmp_path)


def test_the_pack_route(make_backend):
    with TestClient(create_app(lambda: make_backend(), observability=False)) as c:
        r = c.post("/context/pack", json={"audience": "sre_console", "query": "what is open?"})
        assert r.status_code == 200
        assert {s["name"] for s in r.json()["sections"]} >= {"summary", "incidents"}
        assert c.post("/context/pack", json={"audience": "everyone"}).status_code == 422
