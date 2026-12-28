"""Console chat model from config: OpenAI tool loop, and the fallback that never repeats an action."""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest
from miva_config import Settings
from miva_voice.console.chat_model import (
    ChatMessage,
    ChatReply,
    FallbackChatModel,
    GeminiChatModel,
    OpenAIChatModel,
    chat_model_for,
)
from miva_voice.conversation.tools import ToolCall, ToolSpec
from pydantic import SecretStr

QUOTA = RuntimeError("429 RESOURCE_EXHAUSTED 'retryDelay': '600s'")
TOOLS = [ToolSpec("check_logs_of_channel", "Recent log lines of a channel", {"type": "object", "properties": {}})]


class FakeChat:
    def __init__(self, name, error=None, tool_first=False):
        self.model, self.error, self.tool_first, self.calls = name, error, tool_first, 0

    async def reply(self, system, history, tools, run_tool, on_text=None):
        self.calls += 1
        if self.tool_first:
            await run_tool(ToolCall("1", "create_ticket", {}))
        if self.error:
            raise self.error
        return ChatReply(self.model)


async def noop_tool(call):
    return {"ok": True}


async def test_the_fallback_answers_when_the_primary_refuses_before_any_tool():
    t = [0.0]
    primary = FakeChat("gemini", QUOTA)
    m = FallbackChatModel(primary, FakeChat("nano"), cooldown_s=900, clock=lambda: t[0])
    assert (await m.reply("s", [], TOOLS, noop_tool)).text == "nano"
    assert (await m.reply("s", [], TOOLS, noop_tool)).text == "nano" and primary.calls == 1  # resting
    t[0] = 601
    primary.error = None
    assert (await m.reply("s", [], TOOLS, noop_tool)).text == "gemini"


async def test_no_fallback_once_a_tool_ran_so_no_action_runs_twice():
    ran = []

    async def tool(call):
        ran.append(call.name)
        return {"ok": True}

    fb = FakeChat("nano")
    m = FallbackChatModel(FakeChat("gemini", TimeoutError(), tool_first=True), fb)
    with pytest.raises(TimeoutError):
        await m.reply("s", [], TOOLS, tool)
    assert ran == ["create_ticket"] and fb.calls == 0


class FakeCompletions:
    """Streams each scripted step as OpenAI does: text in pieces, tool calls in pieces (id + name first, then the
    arguments split across chunks)."""

    def __init__(self, steps):
        self.steps, self.sent = list(steps), []

    async def create(self, **kw):
        self.sent.append(json.loads(json.dumps(kw, default=str)))
        text, calls = self.steps.pop(0)

        async def stream():
            for word in (text or "").split(" ") if text else []:
                yield NS(choices=[NS(delta=NS(content=word + " ", tool_calls=None))])
            for i, (name, args) in enumerate(calls):
                raw = json.dumps(args)
                yield NS(
                    choices=[
                        NS(
                            delta=NS(
                                content=None,
                                tool_calls=[
                                    NS(index=i, id=f"c{i}", function=NS(name=name, arguments=raw[: len(raw) // 2]))
                                ],
                            )
                        )
                    ]
                )
                yield NS(
                    choices=[
                        NS(
                            delta=NS(
                                content=None,
                                tool_calls=[
                                    NS(index=i, id=None, function=NS(name=None, arguments=raw[len(raw) // 2 :]))
                                ],
                            )
                        )
                    ]
                )
            yield NS(choices=[])  # a usage-only chunk

        return stream()


async def test_openai_chat_streams_text_and_runs_tools_said_in_the_same_turn():
    comp = FakeCompletions([("Checking the CH-04 logs.", [("check_logs_of_channel", {"channel": "CH-04"})]),
                            ("CH-04 is healthy.", [])])  # fmt: skip
    m = OpenAIChatModel(Settings(_env_file=None), "gpt-5-nano", client=NS(chat=NS(completions=comp)))
    seen, shown = [], []

    async def tool(call):
        seen.append((call.name, call.args))
        return {"ok": True, "status": "done"}

    async def on_text(so_far):
        shown.append(so_far)

    out = await m.reply("system", [ChatMessage("user", "check CH-04")], TOOLS, tool, on_text)
    assert seen == [("check_logs_of_channel", {"channel": "CH-04"})]  # arguments put back together
    assert out.text == "Checking the CH-04 logs.\n\nCH-04 is healthy." and out.steps == 2
    assert shown[0] == "Checking" and shown[-1] == out.text  # streamed, each one the reply so far
    assert comp.sent[0]["stream"] is True and comp.sent[0]["tools"][0]["function"]["name"] == "check_logs_of_channel"
    assistant = comp.sent[1]["messages"][-2]
    assert assistant["tool_calls"][0]["function"]["arguments"] == '{"channel": "CH-04"}'
    assert comp.sent[1]["messages"][-1]["role"] == "tool"  # the tool result went back as data


async def test_gemini_chat_streams_text_and_runs_the_tool_from_the_same_stream(monkeypatch):
    from google.genai import types
    from miva_voice.console import chat_model

    call = types.FunctionCall(id="f1", name="check_logs_of_channel", args={"channel": "CH-04"})
    steps = [
        [[types.Part(text="Checking ")], [types.Part(text="the logs."), types.Part(function_call=call)]],
        [[types.Part(text="All "), types.Part(text="thinking", thought=True)], [types.Part(text="clear.")]],
    ]  # fmt: skip

    async def fake_stream(cfg, *, model, contents, config):
        for parts in steps.pop(0):
            yield NS(candidates=[NS(content=types.Content(role="model", parts=parts))])

    monkeypatch.setattr(chat_model, "generate_stream", fake_stream)
    shown, ran = [], []

    async def tool(call):
        ran.append(call.name)
        return {"ok": True}

    async def on_text(so_far):
        shown.append(so_far)

    out = await GeminiChatModel(Settings(_env_file=None)).reply("s", [ChatMessage("user", "hi")], TOOLS, tool, on_text)
    assert ran == ["check_logs_of_channel"]
    assert out.text == "Checking the logs.\n\nAll clear." and "thinking" not in "".join(shown)  # thoughts never shown
    assert shown == ["Checking", "Checking the logs.", "Checking the logs.\n\nAll", "Checking the logs.\n\nAll clear."]


async def test_a_partial_reply_is_withdrawn_when_the_fallback_answers_anew():
    class Streams(FakeChat):
        async def reply(self, system, history, tools, run_tool, on_text=None):
            await on_text("Let me")
            raise QUOTA

    shown = []

    async def on_text(so_far):
        shown.append(so_far)

    out = await FallbackChatModel(Streams("gemini"), FakeChat("nano")).reply("s", [], TOOLS, noop_tool, on_text)
    assert shown == ["Let me", ""] and out.text == "nano"


def test_chat_model_comes_from_config():
    both = chat_model_for(Settings(_env_file=None, google_api_key=SecretStr("g"), openai_api_key=SecretStr("o")))
    assert isinstance(both, FallbackChatModel)
    assert (both.primary.model, both.fallback.model) == ("gpt-6-luna", "gemini-3.8-flash")
    assert isinstance(chat_model_for(Settings(_env_file=None, google_api_key=SecretStr("g"))), GeminiChatModel)
    assert isinstance(chat_model_for(Settings(_env_file=None, openai_api_key=SecretStr("o"))), OpenAIChatModel)
