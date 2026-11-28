"""Guardrail tests. These must never be skipped or weakened."""

from datetime import UTC, datetime, timedelta

import pytest
from miva_config import settings
from miva_contracts import ActionRequest, Approval, Speaker, SpeakerTrust
from miva_mcp.audit import AuditLog
from miva_mcp.dispatcher import Dispatcher
from miva_mcp.guardrails.approvals import ApprovalError, ApprovalStore
from miva_mcp.guardrails.policy_engine import PolicyEngine
from miva_mcp.registry import ToolRegistry


@pytest.fixture
def setup():
    policy = PolicyEngine.from_dir(settings().policy_dir)
    reg = ToolRegistry()
    calls = []

    async def copy_asset(**kw):
        calls.append(kw)
        return {"copied": True}

    async def get_asset_status(**kw):
        return {"A": "ok", "B": "truncated"}

    reg.register("copy_asset", copy_asset)
    reg.register("get_asset_status", get_asset_status)
    reg.register("delete_asset", copy_asset)
    now = [datetime.now(UTC)]
    approvals = ApprovalStore(ttl_seconds=30, clock=lambda: now[0])
    d = Dispatcher(policy, reg, approvals, AuditLog())
    return d, calls, now


def req(tool):
    return ActionRequest(incident_id="INC-1", tool=tool, args={}, requested_by="executor")


lead = Speaker(speaker_id="s1", display_name="Asha", role="shift_lead", trust=SpeakerTrust.HIGH)
stranger = Speaker(speaker_id="s9", display_name="Background voice", role=None)


async def test_read_only_runs_without_approval(setup):
    d, _, _ = setup
    r = await d.request(req("get_asset_status"))
    assert r.ok and r.status == "done"


async def test_unknown_tool_denied(setup):
    d, _, _ = setup
    r = await d.request(req("format_disk"))
    assert r.status == "denied"


async def test_forbidden_tool_denied_even_if_registered(setup):
    d, calls, _ = setup
    r = await d.request(req("delete_asset"))
    assert r.status == "denied" and not calls


async def test_medium_needs_approval_then_runs(setup):
    d, calls, _ = setup
    r = await d.request(req("copy_asset"), readback="Copy CH07 A to B?")
    assert r.status == "pending_approval" and not calls
    done = await d.approve(Approval(token=r.pending.token, speaker=lead, approved=True))
    assert done.ok and calls


async def test_unauthorised_speaker_cannot_approve(setup):
    d, calls, _ = setup
    r = await d.request(req("copy_asset"))
    with pytest.raises(ApprovalError):
        await d.approve(Approval(token=r.pending.token, speaker=stranger, approved=True))
    assert not calls


async def test_token_is_single_use(setup):
    d, _, _ = setup
    r = await d.request(req("copy_asset"))
    await d.approve(Approval(token=r.pending.token, speaker=lead, approved=True))
    with pytest.raises(ApprovalError):
        await d.approve(Approval(token=r.pending.token, speaker=lead, approved=True))


async def test_token_expires(setup):
    d, calls, now = setup
    r = await d.request(req("copy_asset"))
    now[0] = now[0] + timedelta(seconds=31)
    with pytest.raises(ApprovalError):
        await d.approve(Approval(token=r.pending.token, speaker=lead, approved=True))
    assert not calls


async def test_wait_cancels_pending(setup):
    d, calls, _ = setup
    r = await d.request(req("copy_asset"))
    assert d.cancel_all("INC-1") == 1
    with pytest.raises(ApprovalError):
        await d.approve(Approval(token=r.pending.token, speaker=lead, approved=True))
    assert not calls


async def test_kill_switch(setup):
    d, _, _ = setup
    d.actions_enabled = False
    r = await d.request(req("copy_asset"))
    assert r.status == "denied"


@pytest.mark.parametrize("trust", [SpeakerTrust.UNKNOWN, SpeakerTrust.LOW])
async def test_low_trust_speaker_cannot_approve_even_with_right_role(setup, trust):
    d, calls, _ = setup
    r = await d.request(req("copy_asset"))
    spoofed = Speaker(speaker_id="m7", display_name="Asha", role="shift_lead", trust=trust)
    with pytest.raises(ApprovalError):
        await d.approve(Approval(token=r.pending.token, speaker=spoofed, approved=True))
    assert not calls


async def test_meet_speaker_with_medium_trust_can_approve(setup):
    d, calls, _ = setup
    r = await d.request(req("copy_asset"))
    meet_lead = Speaker(speaker_id="m1", display_name="Asha", role="shift_lead", trust=SpeakerTrust.MEDIUM)
    done = await d.approve(Approval(token=r.pending.token, speaker=meet_lead, approved=True))
    assert done.ok and calls
