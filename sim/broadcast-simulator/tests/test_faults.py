from miva_simulator.faults import FAULT_DOMAIN, FaultType


def test_every_fault_has_a_domain():
    assert set(FAULT_DOMAIN) == set(FaultType)
