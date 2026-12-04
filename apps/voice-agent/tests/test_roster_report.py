"""Who is on the bridge goes to the backend (POST /meetings/roster): on a change, as a heartbeat, ended on leave.

Found live: the SRE dashboard's live bridges never listed anyone in the call, and the bridge vanished when the
incident was mitigated while people were still talking.
"""

from __future__ import annotations

from datetime import UTC, datetime

from miva_voice.core.bus import EventBus
from miva_voice.core.events import Participant, RosterSnapshot
from miva_voice.core.topics import ROSTER
from miva_voice.meet.roster_report import names_of, report_roster
from miva_voice.testing.fakes import FakeReporter

NOW = datetime(2026, 12, 4, 9, 2, tzinfo=UTC)


def snap(*names: str) -> RosterSnapshot:
    people = [Participant("me", "MIVA", is_self=True)] + [Participant(f"p{i}", n) for i, n in enumerate(names)]
    return RosterSnapshot(NOW, tuple(people))


async def run(snaps, *, state=lambda: "listening", every_s=30.0, clock=None, rep=None):
    bus, rep = EventBus(), rep or FakeReporter()
    sub = bus.subscribe(ROSTER)
    for s in snaps:
        bus.publish(ROSTER, s)
    bus.close()
    await report_roster(sub, rep, incident_id="INC-1", session_id="MEET-1", miva_state=state, every_s=every_s,
                        clock=clock or (lambda: 0.0))  # fmt: skip
    return rep


async def test_sends_on_change_only_never_miva_itself():
    rep = await run([snap(), snap("Asha"), snap("Asha"), snap("Asha", "Mei"), snap("Mei")])
    assert [r.participants for r in rep.rosters] == [[], ["Asha"], ["Asha", "Mei"], ["Mei"]]
    assert all(r.incident_id == "INC-1" and not r.ended for r in rep.rosters)


async def test_heartbeat_and_miva_state_changes_are_sent():
    t = iter([0.0, 0.0, 10.0, 10.0, 31.0, 31.0])
    states = iter(["listening", "listening", "engaged"])
    rep = await run([snap("Asha"), snap("Asha"), snap("Asha")], state=lambda: next(states), clock=lambda: next(t))
    assert [r.miva_state for r in rep.rosters] == ["listening", "thinking"]


async def test_a_failing_backend_never_stops_the_reporter():
    rep = await run([snap("Asha"), snap("Mei")], rep=FakeReporter(fail=True))
    assert rep.rosters == []


def test_names_are_trimmed_deduped_and_blank_ones_dropped():
    assert names_of(snap(" Asha ", "Asha", "", "x" * 300)) == ["Asha", "x" * 120]


async def test_leaving_tells_the_backend_the_call_ended():
    from .test_reporting import _app, _Session

    rep = FakeReporter()
    app = await _app(rep)
    app.session = _Session("INC-9")
    await app.leave()
    assert [(r.incident_id, r.ended) for r in rep.rosters] == [("INC-9", True)]
    await app.__aexit__(None, None, None)
