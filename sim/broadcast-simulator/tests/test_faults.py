from miva_simulator.faults import FAULT_DOMAIN, Estate, FaultType


def test_every_fault_has_a_domain():
    assert set(FAULT_DOMAIN) == set(FaultType)


def test_healthy_estate_emits_clean_logs_for_every_channel_and_side():
    logs = Estate().readings()
    assert len(logs) == 4 * 2 * 3
    assert all(e.level == "INFO" for e in logs)


def test_faults_change_what_the_estate_reports():
    est = Estate()
    est.inject(FaultType.SOURCE_FEED_LOSS, "CH-04")
    est.inject(FaultType.PROBE_OFFLINE, "CH-02")
    logs = est.readings()
    lost = [e for e in logs if e.channel == "CH-04" and e.system == "source" and e.attrs["signal"] == "lost"]
    assert [e.side.value for e in lost] == ["A"]  # the on-air side
    assert not [e for e in logs if e.channel == "CH-02" and e.system == "probe" and e.side.value == "A"]
    assert [h.status for h in est.health() if h.channel == "CH-04"] == ["down", "ok"]
    est.clear()
    assert all(e.level == "INFO" for e in est.readings())


def test_pods_show_faults_and_a_restart_clears_that_domain_only():
    est = Estate()
    est.inject(FaultType.SOURCE_FEED_LOSS, "CH-04")
    est.inject(FaultType.PROBE_OFFLINE, "CH-04")
    pods = {p["pod"]: p for p in est.pods("CH-04")}
    assert pods["source-ch-04-a"]["status"] == "degraded" and pods["probe-ch-04-a"]["status"] == "degraded"
    assert pods["playout-ch-04-a"]["status"] == "running"
    out = est.restart("CH-04", "source")
    assert out["cleared_faults"] == ["source_feed_loss"]
    assert est.faults["CH-04"] == {FaultType.PROBE_OFFLINE}
    assert est.pods("CH-04", "source")[0]["restarts"] == 1
