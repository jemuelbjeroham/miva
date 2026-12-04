import pytest
from miva_backend.application import BackendApp
from miva_backend.classifiers.severity import GeminiSeverity
from miva_backend.state.archive import MemoryArchive
from miva_backend.state.store import MemoryStateStore
from miva_backend.testing import Clock, FakeJev, FakeLLM, FakeTools, FakeVoice, meeting_ok, phone_ok, search_then_plan
from miva_config import Settings
from miva_contracts import Severity
from miva_contracts.incident import (
    BridgeBrief,
    Hypothesis,
    IncidentSummary,
    TroubleshootingPlan,
    TroubleshootStep,
    TroubleshootTurn,
)


@pytest.fixture
def cfg() -> Settings:
    s = Settings(_env_file=None)
    s.detector.health_poll_enabled = False
    s.agents.incident_memory = "memory"  # never write the repo's .miva/knowledge from tests
    s.meet_bot_token = None
    s.ticketing.matcher = "lexical"  # never load the cross-encoder's weights in unit tests
    s.knowledge.reranker = "lexical"  # ... nor the reranker's
    s.knowledge.retrieval = "local"  # never reach a Neo4j from unit tests
    s.state.history = "none"  # durable history: its own tests (test_graphstore.py)
    s.triage.enabled = False  # the duplicate check + tickets for detected incidents: test_triage.py
    s.auth.enabled = False  # sign-in and roles: test_auth.py
    s.neo4j_password = None
    return s


def plan() -> TroubleshootingPlan:
    return TroubleshootingPlan(
        summary="Side A lost its contribution feed; B is healthy.",
        hypotheses=[Hypothesis(cause="Contribution link down", likelihood="high", evidence=["signal=lost on A"])],
        steps=[
            TroubleshootStep(n=1, action="Check feed health", tool="get_source_feed_health", why="confirm"),
            TroubleshootStep(n=2, action="Switch to B", tool="switch_source_input", why="restore"),
            TroubleshootStep(n=3, action="Do magic", tool="rm_rf_everything", why="invented tool"),
        ],
        citations=["RB-SOURCE-001", "MADE-UP-9"],
        confidence="high",
    )


def fake_llms() -> dict:
    return {
        "severity": FakeLLM({GeminiSeverity: GeminiSeverity(label="SEV2", reason="unclear")}),
        "meeting": FakeLLM({BridgeBrief: BridgeBrief(title="SEV1 CH-04: feed lost", description="d", impact="black")}),
        "troubleshooting": FakeLLM({TroubleshootTurn: search_then_plan(plan())}),
        "rule_editor": FakeLLM(),
        "summarizer": FakeLLM(
            {
                IncidentSummary: IncidentSummary(
                    headline="CH-04 A lost its feed; B took over",
                    what_happened="A went black; switched to B; fibre patch reseated.",
                    impact="About a minute of black on air.",
                    root_cause="Loose fibre patch on A.",
                    what_worked=["switch_source_input to B"],
                )
            }
        ),
    }


@pytest.fixture
def make_backend(cfg):
    """BackendApp with in-memory state and fakes for every external service."""

    def make(**kw):
        defaults = dict(
            store=MemoryStateStore(),
            archive=MemoryArchive(),
            jev=FakeJev({"on_air_impact_now": 0.95}),
            llms=fake_llms(),
            tools=FakeTools({"meeting_create": meeting_ok(), "phone_call": phone_ok()}),
            voice=FakeVoice(),
            clock=Clock(),
            background=False,
            knowledge_ingestion=None,  # no HTTP to the ingestion service; test_learning passes a fake
        )
        return BackendApp(cfg, **(defaults | kw))

    return make


SEV = Severity
