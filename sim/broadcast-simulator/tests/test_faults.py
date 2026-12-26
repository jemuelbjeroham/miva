"""The estate model, faults, probes and the five demo chaos scenarios (no ffmpeg: NullRenderer, fake clock)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from miva_contracts.estate import FaultRequest
from miva_simulator import estate as estate_mod
from miva_simulator.chaos import DEMO, SCENARIOS
from miva_simulator.engine import Simulator
from miva_simulator.faults import FaultError
from miva_simulator.model import impairments


class Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
        self.m = 1000.0

    def now(self) -> datetime:
        return self.t

    def mono(self) -> float:
        return self.m

    def advance(self, s: float) -> None:
        self.t += timedelta(seconds=s)
        self.m += s


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def sim(clock: Clock, tmp_path: Path) -> Simulator:
    return Simulator(estate_mod.load(), media=False, live_dir=tmp_path, clock=clock.now, mono=clock.mono)


def run(sim: Simulator, clock: Clock, seconds: int) -> None:
    for _ in range(seconds):
        sim.tick()
        clock.advance(1)


def alarms(sim: Simulator, source: str) -> dict[str, str]:
    return {a.kind: a.severity for a in sim.sources[source].alarms}


def test_estate_shape_paths_shared_link_and_blast_radius():
    est = estate_mod.load()
    assert len(est.tiles) == 14  # 6 channels x A/B + a link + a studio
    assert est.tiles["CH-04-A"].chain == (
        "source-ch04-a", "playout-ch04-a", "frame_sync-ch04-a", "audio-ch04-a", "encoder-ch04-a",
    )  # fmt: skip
    assert est.tiles["CH-09-B"].chain[0] == "link-1"  # the live channel takes the satellite link as input
    assert {t.id for t in est.tiles_through("link-1")} == {"LINK-1", "CH-09-A", "CH-09-B"}
    assert {t.id for t in est.tiles_through("encoder-ch04-a")} == {"CH-04-A"}


def test_a_healthy_estate_has_no_alarms(sim: Simulator, clock: Clock):
    run(sim, clock, 15)
    assert all(not s.alarms and s.status == "ok" for s in sim.sources.values())
    assert {s.id for s in sim.sources.values() if s.on_air} == {f"{c}-A" for c in sim.estate.channels}


@pytest.mark.parametrize(
    ("scenario", "source", "expect"),
    [
        ("encoder", "CH-01-A", {"macroblocking": "warning"}),
        ("playout", "CH-11-A", {"black": "critical", "silence": "critical"}),
        ("monitoring", "CH-02-A", {"freeze": "critical"}),
        ("lipsync", "CH-04-A", {"lipsync": "critical"}),
        ("mute", "CH-07-A", {"silence": "critical"}),
    ],
)
def test_each_demo_scenario_raises_its_alarm_on_its_source_only_and_a_restart_fixes_it(
    sim: Simulator, clock: Clock, scenario: str, source: str, expect: dict
):
    s = SCENARIOS[scenario]
    assert scenario in DEMO
    sim.inject(FaultRequest(kind=s.kind, channel=s.channel, side=s.side, params=s.params))
    run(sim, clock, 45)
    assert alarms(sim, source) == expect
    assert [x.id for x in sim.sources.values() if x.alarms] == [source]  # the B path and other channels are fine

    system = sim.faults.active[next(iter(sim.faults.active))].system
    res = sim.restart(s.channel, system)
    assert res.cleared_faults == [s.kind]
    run(sim, clock, 6)
    assert not sim.sources[source].alarms


def test_alarms_wait_for_their_hold_time(sim: Simulator, clock: Clock):
    sim.inject(FaultRequest(kind="audio_mute", channel="CH-07"))
    run(sim, clock, 3)
    assert not sim.sources["CH-07-A"].alarms  # silence must hold 4 s (natural pauses are shorter)
    run(sim, clock, 3)
    assert "silence" in alarms(sim, "CH-07-A")


def test_lipsync_drifts_in_over_the_ramp(sim: Simulator, clock: Clock):
    sim.inject(FaultRequest(kind="lipsync_drift", channel="CH-04", params={"target_ms": 160, "ramp_s": 40}))
    run(sim, clock, 10)
    assert sim.sources["CH-04-A"].metrics.lipsync_ms == pytest.approx(36, abs=5)
    assert not sim.sources["CH-04-A"].alarms  # still under +45 ms
    run(sim, clock, 35)
    assert sim.sources["CH-04-A"].metrics.lipsync_ms == 160
    assert sim.sources["CH-04-A"].alarms[0].value == "+160 ms"


def test_the_link_takes_down_everything_it_feeds(sim: Simulator, clock: Clock):
    sim.inject(FaultRequest(kind="link_loss", channel="LINK-1", side=None))
    run(sim, clock, 5)
    hit = {s.id for s in sim.sources.values() if "no_signal" in alarms(sim, s.id)}
    assert hit == {"LINK-1", "CH-09-A", "CH-09-B"}


def test_off_air_black_is_a_warning_and_changeover_moves_the_tally(sim: Simulator, clock: Clock):
    sim.inject(FaultRequest(kind="playout_black", channel="CH-11", side="B"))
    run(sim, clock, 12)
    assert alarms(sim, "CH-11-B")["black"] == "warning"
    assert sim.changeover("CH-11", "B").changed
    run(sim, clock, 1)
    assert sim.sources["CH-11-B"].on_air and not sim.sources["CH-11-A"].on_air
    assert alarms(sim, "CH-11-B")["black"] == "critical"


def test_a_false_freeze_comes_from_the_probe_not_the_picture(sim: Simulator, clock: Clock):
    sim.inject(FaultRequest(kind="probe_false_freeze", channel="CH-02"))
    assert impairments(sim.estate.tiles["CH-02-A"], sim.faults, clock.now()).black is False
    run(sim, clock, 3)
    probe = [e for e in sim.logs() if e.system == "probe" and e.channel == "CH-02" and e.side and e.side.value == "A"]
    assert probe[-1].attrs["frozen"] is True and probe[-1].attrs["black"] is False


def test_the_earlier_catalogue_still_reports_what_the_detector_rules_expect(sim: Simulator, clock: Clock):
    sim.faults.inject_legacy("source_feed_loss", "CH-04")
    sim.faults.inject_legacy("asset_truncated_side_b", "CH-02")
    sim.faults.inject_legacy("probe_offline", "CH-07")
    run(sim, clock, 3)
    logs = sim.logs()

    def one(system: str, ch: str, side: str):
        return [e for e in logs if e.system == system and e.channel == ch and e.side and e.side.value == side]

    assert one("source", "CH-04", "A")[0].attrs["signal"] == "lost"
    assert one("playout", "CH-02", "B")[0].attrs["duration_delta_s"] == 1080
    assert one("playout", "CH-02", "A")[0].attrs["duration_delta_s"] == 0
    assert not one("probe", "CH-07", "A") and sim.sources["CH-07-A"].status == "idle"
    assert one("playout", "CH-04", "A")[0].attrs["output"] == "black"  # no input: playout passes black on


def test_a_healthy_estate_logs_only_info(sim: Simulator, clock: Clock):
    run(sim, clock, 3)
    logs = sim.logs()
    assert len(logs) > 70 and {e.level for e in logs} == {"INFO"}


def test_faults_are_checked_against_the_estate(sim: Simulator):
    with pytest.raises(FaultError):
        sim.inject(FaultRequest(kind="encoder_degraded", channel="CH-99"))
    with pytest.raises(FaultError):
        sim.inject(FaultRequest(kind="link_loss", channel="CH-04"))  # CH-04 plays from its own server
    assert [f.component_id for f in sim.inject(FaultRequest(kind="link_loss", channel="CH-09"))] == ["link-1"]
    both = sim.inject(FaultRequest(kind="audio_mute", channel="CH-02", side=None))
    assert sorted(f.component_id for f in both) == ["audio-ch02-a", "audio-ch02-b"]


def test_pods_show_faults_and_a_restart_counts(sim: Simulator):
    sim.inject(FaultRequest(kind="encoder_crash", channel="CH-01"))
    pods = {p.pod: p for p in sim.components("CH-01")}
    assert pods["encoder-ch01-a"].status == "down" and pods["encoder-ch01-b"].status == "running"
    sim.restart("CH-01", "encoder")
    assert {p.restarts for p in sim.components("CH-01", "encoder")} == {1}


def test_topology_has_paths_feeds_and_probes(sim: Simulator):
    topo = sim.topology()
    rels = {(e.src, e.dst, e.rel) for e in topo.edges}
    assert ("CH-04", "path-ch-04-a", "HAS_PATH") in rels
    assert ("link-1", "source-ch09-a", "FEEDS") in rels
    assert ("probe-ch04-a", "encoder-ch04-a", "MONITORS") in rels


# ------------------------------------------------------------------ the interview demo: playout pod crashes on CH-11
def router(sim: Simulator, channel: str):
    return next(e for e in sim.logs() if e.system == "router" and e.channel == channel)


def test_a_one_side_pod_crash_changes_over_at_once_and_leaves_the_channel_unprotected(sim: Simulator, clock: Clock):
    s = SCENARIOS["pod-crash"]
    sim.inject(FaultRequest(kind=s.kind, channel=s.channel, side=s.side))
    assert sim.on_air["CH-11"] == "B"  # switched in the same call: no log line shows the lost side on air
    onset = [e for e in sim.logs() if e.channel == "CH-11" and e.level == "ERROR"]
    assert [e.message for e in onset] == ["playout engine exited unexpectedly (exit code 139); pod not ready"]
    run(sim, clock, 12)
    assert sim.sources["CH-11-B"].on_air and sim.sources["CH-11-B"].status == "ok"
    assert alarms(sim, "CH-11-A") == {"no_signal": "critical"}  # a dead path is red, on air or not
    assert not sim.sources["CH-11-A"].on_air
    r = router(sim, "CH-11")
    assert (r.attrs["protection"], r.side.value, r.attrs["on_air"], r.attrs["on_air_output"]) == (
        "lost", "A", False, "ok",
    )  # fmt: skip
    playout = [e for e in sim.logs() if e.system == "playout" and e.channel == "CH-11" and e.side.value == "A"]
    assert {"status": "down", "output": "none", "on_air": False}.items() <= playout[0].attrs.items()
    assert {p.pod: p.status for p in sim.components("CH-11", "playout")} == {
        "playout-ch11-a": "down", "playout-ch11-b": "running",
    }  # fmt: skip

    res = sim.restart("CH-11", "playout", "A")  # the fix (restart_pod, approved on the console)
    assert res.cleared_faults == ["playout_crash"]
    run(sim, clock, 4)
    assert router(sim, "CH-11").attrs["protection"] == "ok"
    assert sim.on_air["CH-11"] == "B"  # non-revertive: a person changes back
    assert not sim.sources["CH-11-A"].alarms


def test_a_pod_crash_on_both_sides_takes_the_channel_off_air(sim: Simulator, clock: Clock):
    s = SCENARIOS["pod-crash-both"]
    faults = sim.inject(FaultRequest(kind=s.kind, channel=s.channel, side=s.side))
    assert {f.component_id for f in faults} == {"playout-ch11-a", "playout-ch11-b"}
    assert sim.on_air["CH-11"] == "A"  # nothing to switch to
    run(sim, clock, 12)
    assert alarms(sim, "CH-11-A") == {"no_signal": "critical"}
    assert "no_signal" in alarms(sim, "CH-11-B")
    r = router(sim, "CH-11")
    assert (r.attrs["protection"], r.side, r.attrs["on_air"], r.attrs["on_air_output"]) == ("none", None, True, "down")
    assert [x.id for x in sim.sources.values() if x.alarms] == ["CH-11-A", "CH-11-B"]  # nothing else is hit

    assert sorted(sim.restart("CH-11", "playout").cleared_faults) == ["playout_crash"]
    run(sim, clock, 4)
    assert router(sim, "CH-11").attrs["protection"] == "ok" and not sim.sources["CH-11-A"].alarms


def test_without_a_changeover_unit_a_lost_on_air_side_stays_on_air(sim: Simulator, clock: Clock):
    sim.inject(FaultRequest(kind="playout_crash", channel="CH-04", side="A"))
    run(sim, clock, 3)
    assert sim.on_air["CH-04"] == "A"
    assert router(sim, "CH-04").attrs["protection"] == "on_air_down"


def test_the_backup_side_going_down_is_unprotected_not_a_changeover(sim: Simulator, clock: Clock):
    sim.inject(FaultRequest(kind="playout_crash", channel="CH-11", side="B"))
    run(sim, clock, 3)
    assert sim.on_air["CH-11"] == "A"
    r = router(sim, "CH-11")
    assert (r.attrs["protection"], r.side.value) == ("lost", "B")


def test_clear_puts_side_a_back_on_air_for_the_next_demo(sim: Simulator, clock: Clock):
    sim.inject(FaultRequest(kind="playout_crash", channel="CH-11", side="A"))
    sim.changeover("CH-04", "B")
    sim.clear("CH-11")
    assert sim.on_air["CH-11"] == "A" and sim.on_air["CH-04"] == "B"  # only the channel cleared
    sim.clear()
    assert set(sim.on_air.values()) == {"A"} and not sim.faults.active
