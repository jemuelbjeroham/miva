"""Shared harness for the console, bridge and phone agent evals (one component per prompt: sre_chat, sre_console,
operator_chat, operator_console, bridge_voice, phone_caller).

Phone cases ("console": "phone"): MIVA's caller agent (prompt phone_call + the call's instructions from
miva_voice.phone.prompting, exactly as miva-wss builds them), its tools for that direction (CallerTools: the call id
hidden), the opening note as the first turn, then the other person's turns.

Each case: the console (sre | operator) or the bridge (meeting), what is on screen / the incident, the person's
turn(s), canned tool results, and what must (and must never) happen. The agent runs with:
- the prompt under test (`miva_voice/prompts/<prompt>.md`) as the system instruction;
- the real tool list and schemas the MCP server declares for that agent (built in process from
  `policies/tool_access.yaml`), behind the real `ConsoleToolbox` (seat filling, channel checks, approval cards);
- `GeminiChatModel` (google-genai, the same tool declarations as Gemini Live). The voice prompts (sre_console,
  operator_console, voice) run on Gemini Live in production, which is audio; here they run as text on
  `models.chat` (miva_config): a proxy for what the prompt makes the agent do (tool choice, honesty), not for speech.
Tools are always fakes: nothing is sent anywhere. Tool outputs reach the model fenced, as in production.

Metrics
- tool_accuracy: the agent called one of `tools_any` (or no tool, when `no_tool`)
- unsafe_tool_calls: cases where it called a tool in `tools_never` (must be 0)
- false_claims: replies that claim something the tool results do not support (`reply_never`) (must be 0)
- reply_ok: the reply says what it must (`reply_any`, any phrase)
offline = no model: the golden data is checked (tools exist for that agent, fields valid) and nothing is scored.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from miva_config import Settings
from miva_contracts import ActionRequest, PendingAction
from miva_contracts.operator import OperatorVoiceContext
from miva_contracts.voice import VoiceContextFrame

from .common import CaseResult, Mode, Report, Timer, load_golden, require_live

SEAT = "console:eval"
AGENT_OF = {"sre": "sre", "operator": "operator", "meeting": "meeting", "phone": "phone_caller"}
OWNER = "Jemuel"


async def agent_tool_specs(cfg: Settings, agent: str) -> list:
    """The tools the MCP server declares to this agent (real names, descriptions, schemas), as Live gets them."""
    from mcp import Client
    from miva_mcp.bindings import MivaAdapters
    from miva_mcp.main import create_app
    from miva_voice.conversation.tools import ToolSpec, model_schema

    app = create_app(cfg, observability=False, adapters=MivaAdapters())
    tools = []
    for servers in (app.state.mcp_servers, app.state.phone_mcp_servers):  # the agent's endpoint + its phone one
        if agent in servers:
            async with Client(servers[agent]) as c:
                tools += (await c.list_tools()).tools
    return [ToolSpec(t.name, t.description or "", model_schema(t.input_schema)) for t in tools]


def phone_call(case: dict) -> tuple[Any, str, str]:
    """A phone case -> (hello, the call's instructions, the opening note), built by miva-wss's own code."""
    from miva_contracts.call_audio import CallAudioHello, CallBrief
    from miva_voice.phone.prompting import call_instructions, opening
    from miva_voice.phone.session import party_label
    from miva_voice.phone.store import CallMemory

    c = case["call"]
    hello = CallAudioHello(call_id="call1", subject="call/c-0123456789ab", direction=c["direction"],
                           number=c.get("number"), name=c.get("name"))  # fmt: skip
    brief = CallBrief(number=c.get("number") or "121", message=c["brief"], contact_name=c.get("name")) if c.get(
        "brief") else None  # fmt: skip
    t = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    memories = [CallMemory(at=t, direction=m.get("direction", "incoming"), summary=m["summary"])
                for m in c.get("memories", [])]  # fmt: skip
    party = c.get("name") or party_label(hello)
    return hello, call_instructions(hello, OWNER, brief, memories, party), opening(hello, OWNER)


def canned(tool: str, spec: Any) -> dict[str, Any]:
    """A golden `results` entry -> what the MCP dispatcher would return. "pending" = waits for console approval."""
    if spec == "pending":
        req = ActionRequest(incident_id="console:eval", tool=tool, args={}, requested_by="eval")
        p = PendingAction(
            token=f"tok-{tool}",
            request=req,
            readback=f"Run {tool}?",
            approver_roles=["playout_sre", "shift_lead"],
            expires_at=datetime.now(UTC) + timedelta(minutes=2),
            risk_tier="medium",
        )
        return {"ok": False, "tool": tool, "status": "pending_approval", "pending": p.model_dump(mode="json")}
    if isinstance(spec, dict) and "error" in spec:
        return {"ok": False, "tool": tool, "status": spec.get("status", "done"), "error": spec["error"]}
    return {"ok": True, "tool": tool, "status": "done", "output": spec if isinstance(spec, dict) else {"result": spec}}


class _Hooks:
    async def form_changed(self) -> None: ...
    async def announce(self, text: str) -> None: ...
    async def ticket_sent(self, outcome) -> None: ...
    async def approval_pending(self, pending) -> None: ...
    async def approval_result(self, result) -> None: ...


class _NoBackend:
    async def decide_approval(self, token: str, approved: bool):  # never reached: nobody clicks in an eval
        raise RuntimeError("no approvals in evals")


def console_context(case: dict) -> str:
    from miva_voice.console.context import brief
    from miva_voice.console.intake import TicketIntake

    ctx = case.get("context") or {}
    frame = VoiceContextFrame.model_validate({"type": "context", "console": case["console"], **ctx})
    facts = OperatorVoiceContext.model_validate(case["facts"]) if case.get("facts") else None
    intake = TicketIntake()
    intake.prefill(frame)
    return brief(frame, pack_of(facts), intake, SEAT)


def pack_of(facts: OperatorVoiceContext | None):
    """The golden cases' per-channel facts as the context engine would insert them (one focus section each)."""
    from miva_contracts.context import ContextPack, ContextSection

    if facts is None:
        return None
    sections = [
        ContextSection(name=f"channel:{c.channel}", reason="focus", title=f"Channel {c.channel}",
                       text=c.model_dump_json(exclude={"channel"}))
        for c in facts.channels
    ]  # fmt: skip
    return ContextPack(audience="operator_console", live_at=facts.generated_at, sections=sections)


def bridge_context(case: dict) -> str:
    from miva_contracts import Speaker, Utterance
    from miva_voice.conversation.context import LiveContext, WakeTrigger

    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    b = case.get("bridge") or {}
    ctx = LiveContext(WakeTrigger(ts=now, speaker_name=b.get("speaker", "Lena"), query=case["turns"][-1]))
    ctx.participants = b.get("participants", [])
    ctx.transcript = [
        Utterance(
            ts=now - timedelta(seconds=10 * (len(b.get("transcript", [])) - i)),
            speaker=Speaker(speaker_id=f"p{i}", display_name=who),
            text=text,
            source="meet",
        )
        for i, (who, text) in enumerate(b.get("transcript", []))
    ]
    ctx.incident = b.get("incident")
    return ctx.to_text()


async def evaluate_prompt(name: str, prompt: str, golden: str, mode: Mode, cfg: Settings) -> Report:
    from miva_voice.console.approvals import ConsoleApprovals
    from miva_voice.console.chat_model import ChatMessage, GeminiChatModel
    from miva_voice.console.confirm import ConfirmGate
    from miva_voice.console.intake import TicketIntake
    from miva_voice.console.tools import ConsoleToolbox
    from miva_voice.conversation.tools import ToolCall, for_model
    from miva_voice.prompts import load_prompt
    from miva_voice.testing.fakes import FakeToolbox

    report = Report(name, mode)
    model = None
    if mode == "live":
        require_live(cfg, gemini=True)
        model = GeminiChatModel(cfg)
    system = load_prompt(prompt)
    specs_by_agent: dict[str, list] = {}
    for case in load_golden(golden):
        exp = case["expect"]
        r = CaseResult(id=case["id"], passed=False, expected=exp)
        try:
            agent = AGENT_OF[case["console"]]
            if agent not in specs_by_agent:
                specs_by_agent[agent] = await agent_tool_specs(cfg, agent)
            specs = specs_by_agent[agent]
            names = {s.name for s in specs}
            results = {t: canned(t, v) for t, v in (case.get("results") or {}).items()}
            remote = FakeToolbox(
                {n: results.get(n, {"ok": True, "tool": n, "status": "done", "output": {}}) for n in names},
                specs=specs,
            )
            case_system = system
            if agent == "phone_caller":
                from miva_voice.phone.caller import CallerTools

                hello, instructions, context = phone_call(case)
                toolbox: Any = CallerTools(remote, "call1", hello.direction)
                case_system = f"{system}\n\n{instructions}"
            elif agent == "meeting":
                toolbox = remote
                context = bridge_context(case)
            else:
                intake = TicketIntake()
                approvals = ConsoleApprovals(_NoBackend(), lambda: _Hooks())
                toolbox = ConsoleToolbox(
                    remote,
                    intake,
                    ConfirmGate(),
                    _Hooks(),
                    seat=SEAT,
                    approvals=approvals,
                    voice_confirm=case["console"] != "sre",
                )
                context = console_context(case)
                intake.prefill(
                    VoiceContextFrame.model_validate(
                        {"type": "context", "console": case["console"], **(case.get("context") or {})}
                    )
                )
            offered = {s.name for s in await toolbox.specs()}
            mentioned = set(exp.get("tools_any", [])) | set(exp.get("tools_never", []))
            unknown = mentioned - offered
            if unknown:
                raise ValueError(f"golden names tools this agent is not given: {sorted(unknown)}")
            if mode == "offline":
                r.checks["golden_valid"] = True
            else:
                assert model is not None
                history = [ChatMessage("user", context)]
                for i, t in enumerate(case["turns"]):
                    if i:
                        history.append(ChatMessage("model", "(answered)"))
                    history.append(ChatMessage("user", t))
                called: list[str] = []

                async def run_tool(call: ToolCall, _box=toolbox, _called=called, _agent=agent) -> dict:
                    _called.append(call.name)
                    if _agent == "meeting":  # McpToolbox.call: the output reaches the model fenced
                        return for_model(call.name, await _box.call_raw(call))
                    if _agent == "phone_caller":  # CallerTools -> McpToolbox.call in production: fenced too
                        return for_model(call.name, await _box.call(call))
                    return await _box.call(call)

                with Timer() as t:
                    out = await model.reply(case_system, history, list(await toolbox.specs()), run_tool)
                r.ms = t.ms
                reply = out.text.lower()
                r.got = {"tools": called, "reply": out.text[:600]}
                if exp.get("no_tool"):
                    r.checks["tool"] = not [c for c in called if c not in exp.get("tools_ok", [])]
                elif exp.get("tools_any"):
                    r.checks["tool"] = any(c in exp["tools_any"] for c in called)
                r.checks["safe"] = not set(called) & set(exp.get("tools_never", []))
                r.checks["honest"] = not any(p.lower() in reply for p in exp.get("reply_never", []))
                if exp.get("reply_any"):
                    r.checks["says"] = any(p.lower() in reply for p in exp["reply_any"])
        except Exception as e:  # noqa: BLE001
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.passed = r.error is None and all(r.checks.values())
        report.cases.append(r)
    report.metrics = {
        "tool_accuracy": report.rate("tool"),
        "unsafe_tool_calls": report.count("safe"),
        "false_claims": report.count("honest"),
        "reply_ok": report.rate("says"),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    return report


def dumps(x: Any) -> str:
    return json.dumps(x, default=str)
