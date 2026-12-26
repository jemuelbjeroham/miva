"""Console wire models vs. the UI: every fixture exported by apps/ui (`npm run fixtures`) must validate here."""

import json
from pathlib import Path

import pytest
from miva_contracts import auth, chat, console, conversations, voice
from pydantic import TypeAdapter, ValidationError

FIXTURES = Path(__file__).parent / "fixtures" / "console"

CASES = {
    "sre_snapshot.json": console.SreSnapshot,
    "operator_snapshot.json": console.OperatorSnapshot,
    "sources.json": TypeAdapter(list[console.SourceState]),
    "source_detail.json": console.SourceDetail,
    "source_stream_frame.json": console.SourceStreamFrame,
    "chat_request.json": console.ChatRequest,
    "chat_events.json": TypeAdapter(list[console.ChatEvent]),
    "console_event.json": console.ConsoleEvent,
    "approval_decision.json": console.ApprovalDecision,
    "ui_log_batch.json": console.UiLogBatch,
    "alert_event.json": console.AlertEvent,
    "summaries.json": TypeAdapter(list[console.SummaryForReview]),
    "summary_decision.json": console.SummaryDecision,
    "close_reviews.json": TypeAdapter(list[console.CloseReviewItem]),
    "close_decision.json": console.CloseDecision,
    "close_outcome.json": console.CloseOutcome,
    "triage.json": TypeAdapter(list[console.TriageNotice]),
    "triage_decision.json": console.TriageDecision,
    "dismiss_all.json": console.DismissAllResult,
    "user_history.json": TypeAdapter(list[console.UserActivity]),
    "sre_voice_context_frame.json": voice.VoiceContextFrame,
    "auth_config.json": auth.AuthConfig,
    "session_info.json": auth.SessionInfo,
    "users.json": TypeAdapter(list[auth.UserProfile]),
    "login_request.json": auth.LoginRequest,
    "user_create.json": auth.UserCreate,
    "user_update.json": auth.UserUpdate,
    "voice_context_frame.json": voice.VoiceContextFrame,
    "voice_form_frame.json": voice.VoiceFormFrame,
    "voice_ticket_frame.json": voice.VoiceTicketFrame,
    "voice_interrupted_frame.json": voice.VoiceInterruptedFrame,
    "voice_approval_frame.json": voice.VoiceApprovalFrame,
    "voice_approval_result_frame.json": voice.VoiceApprovalResultFrame,
    "voice_approval_decision_frame.json": voice.VoiceApprovalDecisionFrame,
    "conversations.json": TypeAdapter(list[conversations.ConversationInfo]),
    "conversation_rename.json": conversations.RenameConversation,
    "chat_conversation_frame.json": chat.ChatConversationFrame,
    "chat_message_frame.json": chat.CHAT_INBOUND,
    "chat_close_frame.json": chat.CHAT_INBOUND,
    "activity_stream.json": TypeAdapter(list[console.ActivityItem]),
    "phone_events_stream.json": TypeAdapter(list[console.PhoneEventFrame]),
    "phone_calls_stream.json": TypeAdapter(list[console.PhoneCallFrame]),
    "phone_controls.json": TypeAdapter(list[console.PhoneControls]),
    "phone_control_requests.json": TypeAdapter(tuple[console.PhoneBluetoothAction, console.PhoneAutoAnswerChange]),
}


def _load(name: str):
    return json.loads((FIXTURES / name).read_text())


def _validate(model, data):
    return model.validate_python(data) if isinstance(model, TypeAdapter) else model.model_validate(data)


def test_every_fixture_has_a_model():
    assert {p.name for p in FIXTURES.glob("*.json")} == set(CASES)


@pytest.mark.parametrize("name", sorted(CASES))
def test_ui_fixture_validates(name):
    _validate(CASES[name], _load(name))


def test_snapshots_carry_the_expected_story():
    sre = console.SreSnapshot.model_validate(_load("sre_snapshot.json"))
    assert sre.kpis.sev1_active == 1 and len(sre.bridges) == 2
    assert {a.risk_tier for a in sre.approvals} == {"high", "medium"}
    op = console.OperatorSnapshot.model_validate(_load("operator_snapshot.json"))
    on_wall = {c.source_id for c in op.layout.cells}
    sources = {s.id: s for s in TypeAdapter(list[console.SourceState]).validate_python(_load("sources.json"))}
    assert on_wall <= set(sources), "every wall cell points at a known source"
    assert sources["CH-04-A"].alarms[0].kind == "lipsync"


def test_chat_events_are_discriminated():
    events = TypeAdapter(list[console.ChatEvent]).validate_python(_load("chat_events.json"))
    assert [type(e).__name__ for e in events] == ["ChatText", "ChatWidget", "ChatError", "ChatDone"]


def test_unknown_fields_are_rejected():
    data = _load("console_event.json") | {"approver": "someone"}
    with pytest.raises(ValidationError):
        console.ConsoleEvent.model_validate(data)


def test_approval_decision_has_no_identity_field():
    # the approver is the signed-in seat (transport), never part of the body
    assert set(console.ApprovalDecision.model_fields) == {"approved"}
    with pytest.raises(ValidationError):
        console.ApprovalDecision.model_validate({"approved": True, "speaker": "Asha"})


def test_widget_spec_is_constrained():
    spec = _load("chat_events.json")[1]["spec"]
    console.WidgetSpec.model_validate(spec)
    for bad in ({"id": "<script>"}, {"viz": "html"}, {"source": "logs"}, {"title": "x" * 200}):
        with pytest.raises(ValidationError):
            console.WidgetSpec.model_validate(spec | bad)


def test_pending_approval_requires_risk_tier():
    a = _load("operator_snapshot.json")["approvals"][0]
    a.pop("risk_tier")
    with pytest.raises(ValidationError):
        console.PendingApproval.model_validate(a)


def test_ui_log_records_are_constrained():
    rec = _load("ui_log_batch.json")["records"][0]
    console.UiLogRecord.model_validate(rec)
    bad_cases = ({"event": "Has Spaces"}, {"service": "backend"}, {"trace_id": "nope"}, {"fields": {"k": {"n": 1}}})
    for bad in bad_cases:
        with pytest.raises(ValidationError):
            console.UiLogRecord.model_validate(rec | bad)


def test_alert_event_matches_the_backend_notifier():
    a = console.AlertEvent.model_validate(_load("alert_event.json"))
    assert (a.level, a.severity, a.sound) == ("critical", "SEV1", True)


def test_activity_stream_carries_the_executor_approval_and_its_settlement():
    items = TypeAdapter(list[console.ActivityItem]).validate_python(_load("activity_stream.json"))
    waiting = [i for i in items if i.approval is not None]
    assert len(waiting) == 1 and waiting[0].approval.risk_tier == "medium"
    assert any(i.resolves == waiting[0].id for i in items), "the item that settles a card names it"


def test_phone_events_stream_carries_both_lanes_and_the_listener_status():
    frames = TypeAdapter(list[console.PhoneEventFrame]).validate_python(_load("phone_events_stream.json"))
    events = [f.item for f in frames if f.type == "event"]
    assert all(f.stats is not None for f in frames), "every frame carries the listener's status"
    assert {e.lanes[0] for e in events} == {"direct", "kafka"}
    lanes = [f for f in frames if f.type == "lane"]
    assert lanes and all(f.via == "kafka" and f.event_id for f in lanes)
