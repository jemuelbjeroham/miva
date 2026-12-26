from miva_backend.detector.engine import DetectorEngine
from miva_backend.detector.rules import load_rules
from miva_backend.ingest.window import EventWindow
from miva_backend.testing import Clock, event
from miva_config import Settings
from miva_contracts import Side
from miva_contracts.incident import RuleSet, ThresholdRule

RULES = load_rules(Settings(_env_file=None).policy_dir / "detection_rules.yaml")


def engine(clock: Clock, rules: RuleSet = RULES) -> DetectorEngine:
    return DetectorEngine(rules, EventWindow(300, 2000, clock), clock)


def test_policy_rules_load_and_ids_are_unique():
    ids = [r.id for r in RULES.rules]
    assert len(ids) == len(set(ids)) >= 6


def test_healthy_traffic_is_quiet():
    c = Clock()
    e = engine(c)
    for _ in range(10):
        for side in (Side.A, Side.B):
            assert e.ingest(event(c, "source", side=side, on_air=side == Side.A, signal="ok", audio_dbfs=-18)) == []
            assert e.ingest(event(c, "probe", side=side, on_air=side == Side.A, black=False)) == []
        c.advance(2)
    assert e.tick() == []


def test_threshold_fires_once_per_cooldown_with_rule_metadata():
    c = Clock()
    e = engine(c)
    sigs = e.ingest(event(c, "playout", side=Side.B, on_air=False, duration_delta_s=1080))
    assert [s.detector for s in sigs] == ["asset_duration_mismatch"]
    s = sigs[0]
    assert s.summary == "CH-04 side B: asset shorter than scheduled by 1080 s"
    assert (s.fault_domain, s.min_severity.value, s.side) == ("playout", "SEV3", Side.B)
    assert s.facts["on_air"] is False
    c.advance(10)
    assert e.ingest(event(c, "playout", side=Side.B, on_air=False, duration_delta_s=1080)) == []
    c.advance(300)
    assert len(e.ingest(event(c, "playout", side=Side.B, on_air=False, duration_delta_s=1080))) == 1


def test_match_needs_min_count_and_reports_the_healthy_other_side():
    c = Clock()
    e = engine(c)
    e.ingest(event(c, "source", side=Side.B, on_air=False, signal="ok", audio_dbfs=-18, health="ok"))
    assert e.ingest(event(c, "source", level="ERROR", on_air=True, signal="lost", audio_dbfs=-18)) == []
    c.advance(2)
    sigs = e.ingest(event(c, "source", level="ERROR", on_air=True, signal="lost", audio_dbfs=-18))
    assert [s.detector for s in sigs] == ["source_feed_loss"]
    assert {"on_air": True, "other_side": "B", "other_side_status": "ok"}.items() <= sigs[0].facts.items()


def test_disagreement_only_against_the_same_side():
    c = Clock()
    e = engine(c)
    # Real outage on A (playout output black) while B's playout is fine: not a probe disagreement.
    e.ingest(event(c, "playout", side=Side.B, output="ok"))
    e.ingest(event(c, "playout", side=Side.A, output="black"))
    assert "probe_disagreement" not in [s.detector for s in e.ingest(event(c, "probe", side=Side.A, black=True))]
    c2 = Clock()
    e2 = engine(c2)
    e2.ingest(event(c2, "playout", side=Side.A, output="ok"))
    fired = []
    for _ in range(10):  # the probe reports once a second; 10 s of black that the playout does not see
        fired += [s.detector for s in e2.ingest(event(c2, "probe", side=Side.A, black=True))]
        c2.advance(1)
    assert fired == ["probe_disagreement"]


def test_a_fade_to_black_is_not_a_probe_disagreement():
    # Found in the live run: one black reading on CH-01 (a dark moment in the clip) opened an incident with the
    # estate healthy. Programme fades last up to 6 s: only a sustained disagreement is a monitoring fault.
    c = Clock()
    e = engine(c)
    e.ingest(event(c, "playout", output="ok"))
    fired = []
    for _ in range(6):
        fired += [s.detector for s in e.ingest(event(c, "probe", black=True))]
        e.ingest(event(c, "playout", output="ok"))
        c.advance(1)
    assert "probe_disagreement" not in fired


def test_absence_fires_after_silence_but_not_for_never_seen_systems():
    c = Clock()
    e = engine(c)
    e.ingest(event(c, "probe", channel="CH-02", black=False))
    e.ingest(event(c, "source", channel="CH-07", signal="ok"))
    c.advance(10)
    assert e.tick() == []
    c.advance(6)
    sigs = e.tick()
    assert [(s.detector, s.channel) for s in sigs] == [("probe_offline", "CH-02")]
    assert sigs[0].summary == "CH-02: probe stopped reporting"


def test_rate_rule_names_the_noisy_system():
    c = Clock()
    e = engine(c)
    out = []
    for _ in range(8):
        out += e.ingest(event(c, "encoder", level="ERROR"))
        c.advance(1)
    assert [s.summary for s in out] == ["CH-04: burst of errors from encoder"]


def test_dry_run_replays_the_window_with_cooldowns():
    c = Clock()
    e = engine(c)
    e.window = EventWindow(3600, 2000, c)
    for minute, delta in ((0, 40), (1, 25), (2, 90)):
        e.window.add(event(Clock(c.t.replace(minute=minute)), "playout", side=Side.B, duration_delta_s=delta))
    c.advance(600)
    current = next(r for r in RULES.rules if r.id == "asset_duration_mismatch")
    stricter = ThresholdRule(**(current.model_dump() | {"value": 60, "cooldown_s": 0}))
    looser = ThresholdRule(**(current.model_dump() | {"value": 10, "cooldown_s": 0}))
    r = e.dry_run(stricter, current)
    # current: fires at 40 s, then 90 s falls inside its 300 s cooldown -> 1. stricter: only the 90 s one.
    assert (r.replayed_events, r.fires_before, r.fires_after) == (3, 1, 1)
    assert e.dry_run(looser, current).fires_after == 3
    assert e.dry_run(looser).fires_before == 0  # a new rule has no "before"


def test_a_stale_ok_before_an_outage_is_not_a_probe_disagreement():
    # Found in the live run: playout A said "ok" a few seconds before it went black; the probe then (rightly)
    # reported black. Only the playout's LATEST state on that side may contradict the probe.
    c = Clock()
    e = engine(c)
    e.ingest(event(c, "playout", output="ok"))
    c.advance(2)
    e.ingest(event(c, "playout", level="WARN", output="black"))
    assert "probe_disagreement" not in [s.detector for s in e.ingest(event(c, "probe", black=True))]


def test_one_side_going_quiet_is_noticed_while_the_other_keeps_reporting():
    # Found in the live run: probe B kept the CH-02 heartbeat fresh while probe A was offline.
    c = Clock()
    e = engine(c)
    for _ in range(10):
        e.ingest(event(c, "probe", channel="CH-02", side=Side.B, black=False))
        if c.t.second < 4:
            e.ingest(event(c, "probe", channel="CH-02", side=Side.A, black=False))
        c.advance(2)
    sigs = e.tick()
    assert [(s.detector, s.side) for s in sigs] == [("probe_offline", Side.A)]


async def test_ingest_yields_the_event_loop_between_events(make_backend):
    """A health poll or log batch is many events: each must give other tasks (/healthz) a turn, or a fault's log
    burst blocks the loop long enough for the liveness probe to restart the backend."""
    import asyncio

    from miva_backend.testing import event

    turns = 0

    async def other_task():
        nonlocal turns
        while True:
            turns += 1
            await asyncio.sleep(0)

    async with make_backend() as be:
        t = asyncio.create_task(other_task())
        await asyncio.sleep(0)
        for _ in range(50):
            await be.ingest(event(be.clock, "playout", output="ok"))
        t.cancel()
    assert turns >= 50


# ------------------------------------------------------------------ the router's protection report (A/B)
def router(c: Clock, protection: str, side: Side | None, on_air_output: str = "ok"):
    return event(c, "router", side=side, level="INFO" if protection == "ok" else "WARN", protection=protection,
                 on_air_output=on_air_output, on_air=protection != "lost")  # fmt: skip


def test_one_path_lost_is_unprotected_with_a_sev2_floor_and_not_off_air():
    c = Clock()
    e = engine(c)
    assert e.ingest(router(c, "ok", None)) == []
    assert e.ingest(router(c, "lost", Side.A)) == []  # one report is not enough
    c.advance(2)
    sigs = e.ingest(router(c, "lost", Side.A))
    assert [s.detector for s in sigs] == ["channel_unprotected"]
    s = sigs[0]
    assert (s.min_severity.value, s.side, s.fault_domain) == ("SEV2", Side.A, "playout")
    assert s.summary == "CH-04: side A lost; on air from the other side with no backup"
    assert s.facts["on_air"] is False


def test_the_on_air_output_lost_is_off_air_with_a_sev1_floor():
    c = Clock()
    e = engine(c)
    e.ingest(router(c, "none", None, "down"))
    c.advance(2)
    sigs = e.ingest(router(c, "none", None, "down"))
    assert [s.detector for s in sigs] == ["channel_off_air"]
    assert sigs[0].min_severity.value == "SEV1"
    assert sigs[0].summary == "CH-04: on-air output lost, the channel is off air"
    assert sigs[0].facts["on_air"] is True
    c.advance(2)  # an on-air side lost with no changeover unit is off air too
    e2 = engine(c)
    for _ in range(2):
        out = e2.ingest(router(c, "on_air_down", Side.A, "down"))
        c.advance(2)
    assert [s.detector for s in out] == ["channel_off_air"]


def test_a_healthy_router_is_quiet():
    c = Clock()
    e = engine(c)
    for _ in range(10):
        assert e.ingest(router(c, "ok", None)) == []
        c.advance(2)
