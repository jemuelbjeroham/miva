"""Post-call diarization of the recording with the file model (`gemini_transcribe_model`), via LangChain
structured output so the result is a validated schema, not free text to parse.

Up to 8 speakers (3+ is experimental per Google), max 30 min of audio per request with diarization on:
longer recordings are split by the caller. Labels are anonymous; names come from `post_call.map_labels`.
"""

from __future__ import annotations

import base64

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from miva_config import Settings
from pydantic import BaseModel, Field

from ..diarization.post_call import DiarizedSegment
from ..prompts import load_prompt

MAX_REQUEST_S = 30 * 60


class _Segment(BaseModel):
    label: str = Field(description="anonymous speaker label: spk_1, spk_2, ...")
    start_s: float = Field(ge=0)
    end_s: float = Field(ge=0)
    text: str


class _Diarization(BaseModel):
    segments: list[_Segment]


def default_chat_model(cfg: Settings) -> BaseChatModel:
    from langchain_google_genai import ChatGoogleGenerativeAI

    kw: dict = {"model": cfg.gemini_transcribe_model, "temperature": 0}
    if cfg.google_genai_use_vertexai:
        kw |= {"vertexai": True, "project": cfg.google_cloud_project, "location": cfg.google_cloud_location}
    elif cfg.google_api_key:
        kw["google_api_key"] = cfg.google_api_key.get_secret_value()
    return ChatGoogleGenerativeAI(**kw)


class GeminiBatchDiarizer:
    def __init__(self, model: BaseChatModel) -> None:
        self.chain = model.with_structured_output(_Diarization)
        self.system = load_prompt("diarize")

    async def diarize(self, wav: bytes, *, max_speakers: int = 8) -> list[DiarizedSegment]:
        audio = {"type": "media", "mime_type": "audio/wav", "data": base64.b64encode(wav).decode()}
        msg = HumanMessage(content=[{"type": "text", "text": f"At most {max_speakers} speakers."}, audio])
        result: _Diarization = await self.chain.ainvoke([SystemMessage(self.system), msg])
        return [DiarizedSegment(s.label, s.start_s, s.end_s, s.text) for s in result.segments if s.end_s > s.start_s]
