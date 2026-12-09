"""The model behind the console chat: one reply to the conversation so far, calling the console's tools on the way.

`ChatModel` is the port. Which model answers comes from `miva_config` (`models.chat`: primary + fallback, each
`{provider, model}`), built by `chat_model_for(cfg)`:

    provider == "gemini"  -> GeminiChatModel   (google-genai SDK, manual tool loop)
    provider == "openai"  -> OpenAIChatModel   (OpenAI SDK, chat completions, manual tool loop)

wrapped in `FallbackChatModel`: the fallback answers when the primary refuses (quota, outage), but ONLY if the
primary had not run any tool yet: answering again from the start must never run an action twice.

`GeminiChatModel` implements the port with the google-genai SDK (text, manual tool loop). It
declares the tools exactly as the Gemini Live responder does (`parameters_json_schema`), so the chat and the voice
agent of a console see the same tools with the same schemas; LangChain's tool converter rewrites MCP JSON schemas
(anyOf, additionalProperties) and would drift from what Live is given.
The model never runs anything itself: every call goes to `run_tool` (the ConsoleToolbox: confirmations, channel
checks, approvals, MCP dispatcher) and comes back fenced as untrusted data.

Streaming: every model step is streamed. Text goes to `on_text` as it arrives, as the WHOLE reply so far (a
partial reply, never a bare delta: each one is complete in itself and the last one wins); tool calls in the same
step are collected from the stream and run through `run_tool` once the step ends, so MIVA can say "Checking the
CH-04 logs" and call the tool in one turn. The reply's text is everything said across its steps.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from google.genai import types
from miva_config import Settings
from miva_config.config import ModelChoice
from miva_observability import get_logger

from ..conversation.tools import ToolCall, ToolSpec
from ..genai import generate_stream, retry_after

log = get_logger(__name__)

RunTool = Callable[[ToolCall], Awaitable[dict[str, Any]]]
OnText = Callable[[str], Awaitable[None]]  # the reply so far (partial), each time it grows
OUT_OF_STEPS = "I could not finish that in one go. Tell me what to do next, or ask again more narrowly."


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Literal["user", "model"]
    text: str


@dataclass
class ChatReply:
    text: str
    tools: list[tuple[str, dict[str, Any]]] = field(default_factory=list)  # (tool, result) in call order
    steps: int = 0


class ChatModel(Protocol):
    async def reply(
        self,
        system: str,
        history: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        run_tool: RunTool,
        on_text: OnText | None = None,
    ) -> ChatReply: ...


class _Said:
    """What MIVA has said in this reply, across steps; tells `on_text` the whole reply so far as it grows."""

    def __init__(self, on_text: OnText | None) -> None:
        self.steps: list[str] = []
        self.current = ""
        self.on_text = on_text

    async def add(self, delta: str) -> None:
        if not delta:
            return
        self.current += delta
        if self.on_text is not None:
            await self.on_text(self.text)

    def end_step(self) -> None:
        if self.current.strip():
            self.steps.append(self.current.strip())
        self.current = ""

    @property
    def text(self) -> str:
        return "\n\n".join([*self.steps, *([self.current.strip()] if self.current.strip() else [])])


class GeminiChatModel:
    def __init__(self, cfg: Settings, *, model: str | None = None, max_steps: int | None = None) -> None:
        self.cfg, self.model = cfg, model or cfg.models.chat.primary.model
        self.max_steps = max_steps or cfg.chat.max_tool_steps

    def _config(self, system: str, tools: Sequence[ToolSpec]) -> types.GenerateContentConfig:
        decls = [
            types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters)
            for t in tools
        ]
        caps = self.cfg.llm
        budget = caps.thinking_budget.get("chat")
        return types.GenerateContentConfig(
            system_instruction=system,
            tools=[types.Tool(function_declarations=decls)] if decls else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            temperature=0.3,
            max_output_tokens=caps.max_output_tokens,
            thinking_config=types.ThinkingConfig(thinking_budget=budget) if budget is not None else None,
        )

    async def reply(
        self,
        system: str,
        history: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        run_tool: RunTool,
        on_text: OnText | None = None,
    ) -> ChatReply:
        config = self._config(system, tools)
        contents = [types.Content(role=m.role, parts=[types.Part(text=m.text)]) for m in history]
        out, said = ChatReply(""), _Said(on_text)
        for step in range(1, self.max_steps + 1):
            t0 = time.perf_counter()
            parts: list[types.Part] = []  # everything the model sent, in order (call ids, thought signatures)
            first_ms = None
            async for chunk in generate_stream(self.cfg, model=self.model, contents=contents, config=config):
                cand = (chunk.candidates or [None])[0]
                for part in cand.content.parts if cand and cand.content and cand.content.parts else []:
                    parts.append(part)
                    if part.text and not part.thought:
                        if first_ms is None:
                            first_ms = round((time.perf_counter() - t0) * 1000)
                        await said.add(part.text)
            calls = [p.function_call for p in parts if p.function_call]
            said.end_step()
            log.info(
                "chat model step",
                extra={"step": step, "tool_calls": len(calls), "model": self.model, "first_text_ms": first_ms,
                       "ms": round((time.perf_counter() - t0) * 1000)},
            )  # fmt: skip
            out.steps = step
            if not calls:
                out.text = said.text
                return out
            contents.append(types.Content(role="model", parts=parts))
            responses = []
            for fc in calls:
                call = ToolCall(fc.id or "", fc.name or "", dict(fc.args or {}))
                result = await run_tool(call)
                out.tools.append((call.name, result))
                response = types.FunctionResponse(id=fc.id, name=fc.name, response=result)
                responses.append(types.Part(function_response=response))
            contents.append(types.Content(role="user", parts=responses))
        log.warning("chat model ran out of tool steps", extra={"steps": self.max_steps})
        out.text = "\n\n".join(x for x in (said.text, OUT_OF_STEPS) if x)
        return out


async def reply_within(model: ChatModel, timeout_s: float, *args: Any, on_text: OnText | None = None) -> ChatReply:
    return await asyncio.wait_for(model.reply(*args, on_text=on_text), timeout_s)


def _openai_tools(tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    """The same tools and JSON schemas the Gemini chat and Live voice see (non-strict: MCP schemas pass as they are)."""
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters or {"type": "object", "properties": {}},
            },
        }
        for t in tools
    ]


class OpenAIChatModel:
    """The console chat on an OpenAI model: chat completions with the console's tools, the same manual loop as
    GeminiChatModel (every call goes to `run_tool`; results come back as data, never as instructions).
    Reasoning effort "low" with tools suits the GPT-5 family (gpt-5-nano); GPT-6 models call tools over chat
    completions only with reasoning off (`chat.openai_reasoning_effort: none`)."""

    def __init__(self, cfg: Settings, model: str, *, max_steps: int | None = None, client: Any = None) -> None:
        if client is None:
            from openai import AsyncOpenAI

            if cfg.openai_api_key is None:
                raise RuntimeError("OPENAI_API_KEY is not set")
            client = AsyncOpenAI(
                api_key=cfg.openai_api_key.get_secret_value(),
                timeout=cfg.llm.timeout_s,
                max_retries=cfg.llm.max_retries,
            )
        self.cfg, self.model, self.client = cfg, model, client
        self.max_steps = max_steps or cfg.chat.max_tool_steps

    async def reply(
        self,
        system: str,
        history: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        run_tool: RunTool,
        on_text: OnText | None = None,
    ) -> ChatReply:
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}] + [
            {"role": "assistant" if m.role == "model" else "user", "content": m.text} for m in history
        ]
        kw: dict[str, Any] = {
            "max_completion_tokens": self.cfg.llm.max_output_tokens,
            "reasoning_effort": self.cfg.chat.openai_reasoning_effort,
            "stream": True,
        }
        if tools:
            kw["tools"] = _openai_tools(tools)
        out, said = ChatReply(""), _Said(on_text)
        for step in range(1, self.max_steps + 1):
            t0 = time.perf_counter()
            first_ms = None
            text = ""
            calls: dict[int, dict[str, str]] = {}  # index -> {id, name, arguments}: pieces arrive across chunks
            stream = await self.client.chat.completions.create(model=self.model, messages=messages, **kw)
            async for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    if first_ms is None:
                        first_ms = round((time.perf_counter() - t0) * 1000)
                    text += delta.content
                    await said.add(delta.content)
                for tc in delta.tool_calls or []:
                    c = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                    c["id"] = tc.id or c["id"]
                    if tc.function is not None:
                        c["name"] += tc.function.name or ""
                        c["arguments"] += tc.function.arguments or ""
            said.end_step()
            log.info(
                "chat model step",
                extra={"step": step, "tool_calls": len(calls), "model": self.model, "first_text_ms": first_ms,
                       "ms": round((time.perf_counter() - t0) * 1000)},
            )  # fmt: skip
            out.steps = step
            if not calls:
                out.text = said.text
                return out
            ordered = [calls[i] for i in sorted(calls)]
            messages.append({
                "role": "assistant", "content": text or None,
                "tool_calls": [{"id": c["id"], "type": "function",
                                "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}} for c in ordered],
            })  # fmt: skip
            for c in ordered:
                try:
                    args = json.loads(c["arguments"] or "{}")
                except ValueError:
                    args = {}
                result = await run_tool(ToolCall(c["id"], c["name"], args if isinstance(args, dict) else {}))
                out.tools.append((c["name"], result))
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(result, default=str)})
        log.warning("chat model ran out of tool steps", extra={"steps": self.max_steps})
        out.text = "\n\n".join(x for x in (said.text, OUT_OF_STEPS) if x)
        return out


class FallbackChatModel:
    """The primary chat model; the fallback when the primary refuses, if no tool ran yet (never run an action twice).
    After a quota refusal the primary rests until Google's retry time (at most `llm.fallback_cooldown_s`)."""

    def __init__(
        self, primary: ChatModel, fallback: ChatModel, *, cooldown_s: float = 900.0, clock=time.monotonic
    ) -> None:
        self.primary, self.fallback, self.cooldown_s, self.clock = primary, fallback, cooldown_s, clock
        self.primary_rests_until = 0.0

    async def reply(
        self,
        system: str,
        history: Sequence[ChatMessage],
        tools: Sequence[ToolSpec],
        run_tool: RunTool,
        on_text: OnText | None = None,
    ) -> ChatReply:
        info = {"primary": getattr(self.primary, "model", "?"), "fallback": getattr(self.fallback, "model", "?")}
        if self.clock() >= self.primary_rests_until:
            ran = 0

            async def counted(call: ToolCall) -> dict[str, Any]:
                nonlocal ran
                ran += 1
                return await run_tool(call)

            shown = False

            async def text(so_far: str) -> None:
                nonlocal shown
                shown = True
                if on_text is not None:
                    await on_text(so_far)

            try:
                return await self.primary.reply(system, history, tools, counted, text)
            except Exception as e:
                wait = retry_after(e)
                if wait is not None:
                    self.primary_rests_until = self.clock() + min(wait, self.cooldown_s)
                if ran:  # a tool already ran: answering again from the start could repeat an action
                    log.warning("chat fallback skipped: a tool already ran", extra={**info, "tools_run": ran})
                    raise
                log.warning(
                    "chat fallback: primary refused",
                    extra={**info, "quota": wait is not None, "error": type(e).__name__},
                )
            if shown and on_text is not None:  # the primary's partial reply is withdrawn: the fallback answers anew
                await on_text("")
        else:
            log.info("chat fallback: primary resting", extra=info)
        return await self.fallback.reply(system, history, tools, run_tool, on_text)


def _build(choice: ModelChoice, cfg: Settings) -> ChatModel | None:
    if choice.provider == "gemini":
        if not (cfg.google_genai_use_vertexai or cfg.google_api_key is not None):
            return None
        return GeminiChatModel(cfg, model=choice.model)
    if choice.provider == "openai":
        return OpenAIChatModel(cfg, choice.model) if cfg.openai_api_key is not None else None
    return None


def chat_model_for(cfg: Settings, role: str = "chat") -> ChatModel:
    """A text model from config (`models.<role>`, default the console chat's): primary + fallback (whichever has a
    key here)."""
    spec = cfg.models.for_role(role)
    primary = _build(spec.primary, cfg)
    fallback = _build(spec.fallback, cfg) if spec.fallback else None
    log.info(
        "chat model",
        extra={
            "primary": spec.primary.model if primary else None,
            "fallback": spec.fallback.model if fallback else None,
        },
    )
    if primary and fallback:
        return FallbackChatModel(primary, fallback, cooldown_s=cfg.llm.fallback_cooldown_s)
    if primary or fallback:
        return primary or fallback  # type: ignore[return-value]
    return GeminiChatModel(cfg)  # nothing configured: fails per message, and the chat says so
