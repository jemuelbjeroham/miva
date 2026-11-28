from evals.runners.run_scenarios import load


def test_smoke_suite_loads_and_has_expectations():
    s = load("smoke")
    assert s and all("expect" in x and "inject" in x for x in s)
