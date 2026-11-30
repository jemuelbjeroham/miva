"""The model behind the console chat: one reply to the conversation so far, calling the console's tools on the way.

`ChatModel` is the port; `GeminiChatModel` implements it with the google-genai SDK (text, manual tool loop). It
declares the tools exactly as the Gemini Live responder does (`parameters_json_schema`), so the chat and the voice
agent of a console see the same tools with the same schemas; LangChain's tool converter rewrites MCP JSON schemas
(anyOf, additionalProperties) and would drift from what Live is given.
The model never runs anything itself: every call goes to `run_tool` (the ConsoleToolbox: confirmations, channel
checks, approvals, MCP dispatcher) and comes back fenced as untrusted data.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from google.genai import types
from miva_config import Settings
from miva_observability import get_logger

from ..conversation.tools import ToolCall, ToolSpec
from ..genai import genai_client

log = get_logger(__name__)

RunTool = Callable[[ToolCall], Awaitable[dict[str, Any]]]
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
        self, system: str, history: Sequence[ChatMessage], tools: Sequence[ToolSpec], run_tool: RunTool
    ) -> ChatReply: ...


class GeminiChatModel:
    def __init__(self, cfg: Settings, *, max_steps: int | None = None) -> None:
        self.cfg, self.model = cfg, cfg.gemini_chat_model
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
        self, system: str, history: Sequence[ChatMessage], tools: Sequence[ToolSpec], run_tool: RunTool
    ) -> ChatReply:
        client = genai_client(self.cfg)
        config = self._config(system, tools)
        contents = [types.Content(role=m.role, parts=[types.Part(text=m.text)]) for m in history]
        out = ChatReply("")
        for step in range(1, self.max_steps + 1):
            t0 = time.perf_counter()
            resp = await client.aio.models.generate_content(model=self.model, contents=contents, config=config)
            calls = resp.function_calls or []
            log.info(
                "chat model step",
                extra={"step": step, "tool_calls": len(calls), "ms": round((time.perf_counter() - t0) * 1000)},
            )
            out.steps = step
            if not calls:
                out.text = (resp.text or "").strip()
                return out
            contents.append(resp.candidates[0].content)  # keeps the call ids and thought signatures
            parts = []
            for fc in calls:
                call = ToolCall(fc.id or "", fc.name or "", dict(fc.args or {}))
                result = await run_tool(call)
                out.tools.append((call.name, result))
                response = types.FunctionResponse(id=fc.id, name=fc.name, response=result)
                parts.append(types.Part(function_response=response))
            contents.append(types.Content(role="user", parts=parts))
        log.warning("chat model ran out of tool steps", extra={"steps": self.max_steps})
        out.text = OUT_OF_STEPS
        return out


async def reply_within(model: ChatModel, timeout_s: float, *args: Any) -> ChatReply:
    return await asyncio.wait_for(model.reply(*args), timeout_s)
