import httpx
import pytest
from miva_backend.classifiers import severity_questions as q
from miva_backend.classifiers.jev_client import JevClient, JevError
from miva_backend.classifiers.severity import GeminiSeverity, SeverityClassifier, decide
from miva_backend.testing import FakeJev, FakeLLM
from miva_contracts import LogEvent, Severity, Side, Signal
from miva_contracts.incident import SeverityJudgments


def J(now=0.05, soon=0.05, red=0.05, mon=0.05):
    return SeverityJudgments(on_air_impact_now=now, on_air_impact_soon=soon, redundancy_lost=red, monitoring_only=mon)


@pytest.mark.parametrize(
    "j,label,row,settled",
    [
        (J(now=0.9), "SEV1", "on_air_now", True),
        (J(soon=0.8), "SEV2", "on_air_soon", True),
        (J(now=0.5), "SEV2", "unsettled_now", False),
        (J(soon=0.5), "SEV3", "unsettled_soon", False),
        (J(mon=0.9, red=0.8), "SEV3", "monitoring_blind", True),
        (J(mon=0.9), "SEV4", "monitoring_only", True),
        (J(red=0.9), "SEV3", "redundancy_lost", True),
        (J(red=0.5), "SEV3", "unsettled_redundancy", False),
        (J(), "SEV4", "no_impact", True),
    ],
)
def test_truth_table_covers_every_row(j, label, row, settled):
    d = decide(j)
    assert (d.label.value, d.row, d.settled) == (label, row, settled)


def sig(min_sev=Severity.SEV4, **facts):
    return Signal(
        detector="source_feed_loss",
        channel="CH-04",
        summary="CH-04 side A: source feed lost",
        side=Side.A,
        min_severity=min_sev,
        facts={"rule_description": "Contribution feed reports signal lost", "on_air": True, **facts},
        evidence=[
            LogEvent(
                system="source",
                channel="CH-04",
                side=Side.A,
                level="ERROR",
                message="input signal lost",
                attrs={"signal": "lost", "nested": {"x": 1}},
            ),
        ],
    )


async def test_jev_settles_it_and_the_state_states_known_facts():
    jev = FakeJev({"on_air_impact_now": 0.97})
    v = await SeverityClassifier(jev, None).classify(sig(other_side="B", other_side_status="ok"))
    assert (v.label, v.source, v.row, v.needs_review, v.model) == ("SEV1", "jev", "on_air_now", False, "jev-1.14.0")
    assert v.judgments.on_air_impact_now == 0.97
    state, questions = jev.requests[0]
    assert set(questions) == set(q.QUESTIONS)
    assert state["affected_side_is_on_air"] is True and state["other_side"] == {"side": "B", "status": "ok"}
    assert state["evidence"][0]["fields"] == {"signal": "lost"}  # nested values dropped


async def test_unsettled_goes_to_gemini_and_stays_flagged_for_review():
    gem = FakeLLM({GeminiSeverity: GeminiSeverity(label="SEV1", reason="side A is on air and lost")})
    v = await SeverityClassifier(FakeJev({"on_air_impact_now": 0.5}), gem).classify(sig())
    assert (v.label, v.source, v.row, v.needs_review) == ("SEV1", "gemini", "unsettled_now->gemini", True)
    assert v.judgments is not None
    assert '<untrusted kind="signal">' in gem.calls[0][2]


async def test_unsettled_without_gemini_keeps_the_conservative_label():
    v = await SeverityClassifier(FakeJev({"on_air_impact_now": 0.5}), FakeLLM()).classify(sig())
    assert (v.label, v.source, v.needs_review) == ("SEV2", "jev", True)


async def test_jev_down_then_gemini_then_rule_floor():
    gem = FakeLLM({GeminiSeverity: GeminiSeverity(label="SEV2", reason="r")})
    v = await SeverityClassifier(FakeJev(error="Jev HTTP 529"), gem).classify(sig())
    assert (v.label, v.source) == ("SEV2", "gemini")
    v = await SeverityClassifier(FakeJev(error="down"), None).classify(sig(min_sev=Severity.SEV2))
    assert (v.label, v.source, v.row, v.needs_review) == ("SEV2", "rule_floor", "no_classifier", True)


async def test_rule_floor_raises_but_never_lowers():
    v = await SeverityClassifier(FakeJev({"monitoring_only": 0.9}), None).classify(sig(min_sev=Severity.SEV2))
    assert (v.label, v.floor_applied, v.row) == ("SEV2", True, "monitoring_only")
    v = await SeverityClassifier(FakeJev({"on_air_impact_now": 0.9}), None).classify(sig(min_sev=Severity.SEV3))
    assert (v.label, v.floor_applied) == ("SEV1", False)


# ------------------------------------------------------------------ Jev HTTP client
def jev_with(handler) -> JevClient:
    return JevClient(
        "k-test", "https://jev.test", "jev-1.14.0", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


async def test_jev_client_sends_the_documented_request_and_reads_nouls():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200, json={"model": "jev-1.14.0", "answers": {"a": {"type": "noul", "noul": 0.81}}})

    ans = await jev_with(handler).ask({"x": 1}, {"a": q.QUESTIONS["on_air_impact_now"]})
    assert ans.noul("a") == 0.81 and ans.model == "jev-1.14.0"
    req = seen[0]
    assert str(req.url) == "https://jev.test/v1/systemone" and req.headers["authorization"] == "Bearer k-test"
    body = httpx.Response(200, content=req.content).json()
    assert body["model"] == "jev-1.14.0" and body["state"] == {"x": 1}
    assert body["questions"]["a"]["type"] == "noul" and set(body["questions"]["a"]["criteria"]) == {"true", "false"}
    with pytest.raises(JevError):
        ans.noul("missing")


async def test_jev_client_retries_overload_and_raises_on_auth_errors():
    calls = {"n": 0}

    def flaky(_req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(529, json={"detail": "overloaded"})
        return httpx.Response(200, json={"model": "m", "answers": {}})

    assert (await jev_with(flaky).ask({}, {})).answers == {}
    assert calls["n"] == 2
    with pytest.raises(JevError, match="401"):
        await jev_with(lambda _r: httpx.Response(401, json={"detail": "bad key"})).ask({}, {})
