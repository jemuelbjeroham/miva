import pytest
from miva_backend.detector.engine import DetectorEngine
from miva_backend.detector.rule_editor import (
    ProposalNotApplicable,
    RuleDraft,
    RuleEditor,
    RuleEditorUnavailable,
    check_change,
)
from miva_backend.detector.rules import load_rules
from miva_backend.ingest.window import EventWindow
from miva_backend.testing import Clock, FakeLLM, event
from miva_config import Settings
from miva_contracts import Severity, Side
from miva_contracts.incident import ThresholdRule

RULES = load_rules(Settings(_env_file=None).policy_dir / "detection_rules.yaml")
ASSET = next(r for r in RULES.rules if r.id == "asset_duration_mismatch")
FEED = next(r for r in RULES.rules if r.id == "source_feed_loss")


def editor(llm=None):
    c = Clock()
    e = DetectorEngine(RULES, EventWindow(300, 100, c), c)
    for d in (40, 90):
        e.window.add(event(c, "playout", side=Side.B, duration_delta_s=d))
    return RuleEditor(e, llm), e, c


def test_deterministic_limits():
    tighter = ASSET.model_copy(update={"value": 60})
    assert check_change("update", tighter, RULES) == []
    assert check_change("add", tighter, RULES) == ["rule 'asset_duration_mismatch' already exists; use update"]
    lower = ASSET.model_copy(update={"min_severity": Severity.SEV4})
    assert check_change("update", lower, RULES) == ["lowers min_severity SEV3 -> SEV4"]
    off = FEED.model_copy(update={"enabled": False})
    assert check_change("disable", off, RULES) == ["disables a SEV2-floor rule"]
    assert check_change("update", ASSET.model_copy(update={"id": "nope_rule"}), RULES) == [
        "no rule 'nope_rule' to update"
    ]


async def test_proposal_from_chat_is_pending_with_a_dry_run_and_fenced_request():
    draft = RuleDraft(action="update", rule=ASSET.model_copy(update={"value": 60}), rationale="Only alert on big gaps")
    llm = FakeLLM({RuleDraft: draft})
    ed, engine, _ = editor(llm)
    p = await ed.propose("only alert when the asset is a minute short", requested_by="console:unverified")
    assert (p.status, p.problems, p.base_version, p.requested_by) == ("pending_approval", [], 1, "console:unverified")
    assert (p.dry_run.fires_before, p.dry_run.fires_after) == (1, 1)
    assert '<untrusted kind="request">' in llm.calls[0][2]
    assert engine.rules is RULES  # nothing applied yet


async def test_apply_only_through_the_approval_hook():
    ed, engine, c = editor()
    tighter = ThresholdRule(**(ASSET.model_dump() | {"value": 60}))
    p = ed.record(RuleDraft(action="update", rule=tighter, rationale="r"), requested_by="console:unverified")
    new = ed.apply(p.id, approved_by="console:seat-3")
    assert new.version == 2 and engine.rules.version == 2
    assert next(r for r in engine.rules.rules if r.id == ASSET.id).value == 60
    engine.window = EventWindow(300, 100, c)  # fresh traffic: 45 s short is now below the threshold, 75 s is not
    assert engine.ingest(event(c, "playout", side=Side.B, duration_delta_s=45)) == []
    assert len(engine.ingest(event(c, "playout", side=Side.B, duration_delta_s=75))) == 1
    with pytest.raises(ProposalNotApplicable, match="not pending"):
        ed.apply(p.id, approved_by="x")
    stale = ed.record(RuleDraft(action="update", rule=tighter, rationale="r"), requested_by="u")
    engine.replace_rules(engine.rules.model_copy(update={"version": 3}))
    with pytest.raises(ProposalNotApplicable, match="rules changed"):
        ed.apply(stale.id, approved_by="x")


async def test_blocked_proposals_cannot_be_applied_and_no_model_means_no_editor():
    ed, _, _ = editor()
    p = ed.record(RuleDraft(action="disable", rule=FEED, rationale="noisy"), requested_by="u")
    assert p.rule.enabled is False and p.problems == ["disables a SEV2-floor rule"]
    with pytest.raises(ProposalNotApplicable, match="blocking problems"):
        ed.apply(p.id, approved_by="x")
    with pytest.raises(RuleEditorUnavailable):
        await ed.propose("anything", requested_by="u")
