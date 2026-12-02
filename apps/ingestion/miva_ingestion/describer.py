"""Images -> text for the image_descriptions collection.

`GeminiImageDescriber`: one image + the text around it (fenced as untrusted) -> a structured `ImageReading`
(kind, description, visible text, entities), with the versioned prompt in prompts/image_description.md. Calls run a
few at a time and are retried after the delay Google asks for on a 429. The raw image is stored in the graph either
way; only the description is embedded.

`AltTextDescriber`: no model: the image's caption / alt text / surrounding heading. Tests, dry runs, offline evals,
and the fallback when Gemini is unavailable.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Literal, Protocol

from google import genai
from google.genai import types
from miva_config import Settings
from miva_contracts.untrusted import fence_untrusted
from pydantic import BaseModel, Field

from .embedding import genai_client, retry_after

log = logging.getLogger(__name__)
PROMPT = Path(__file__).resolve().parent / "prompts" / "image_description.md"


class ImageReading(BaseModel):
    kind: Literal["diagram", "screenshot", "chart", "photo", "table_image", "logo", "other"]
    description: str = Field(max_length=2000)
    visible_text: str = Field(default="", max_length=1000)
    entities: list[str] = Field(default_factory=list, max_length=30)

    def as_text(self) -> str:
        parts = [self.description.strip()]
        if self.visible_text.strip():
            parts.append(f"Text in the image: {self.visible_text.strip()}")
        if self.entities:
            parts.append("Shows: " + ", ".join(self.entities))
        return "\n".join(parts)


class ImageDescriber(Protocol):
    model: str

    async def describe(self, data: bytes, mime: str, context: str) -> ImageReading: ...


class AltTextDescriber:
    model = "alt-text"

    async def describe(self, data: bytes, mime: str, context: str) -> ImageReading:
        text = context.strip() or "An image with no caption."
        return ImageReading(kind="other", description=f"Image: {text}"[:2000])


def load_prompt() -> str:
    raw = PROMPT.read_text()
    return "\n".join(line for line in raw.splitlines() if not line.startswith("<!--")).strip()


class GeminiImageDescriber:
    def __init__(self, cfg: Settings, client: genai.Client | None = None, *, max_wait_s: float = 60.0) -> None:
        self.model = cfg.gemini_image_description_model
        self.client = client or genai_client(cfg)
        self.sem = asyncio.Semaphore(cfg.knowledge.describe_concurrency)
        self.system = load_prompt()
        self.max_wait_s = max_wait_s
        self.calls = 0

    async def describe(self, data: bytes, mime: str, context: str) -> ImageReading:
        ctx = fence_untrusted(context, "document context", 1500) if context.strip() else "(no context)"
        parts = [types.Part.from_bytes(data=data, mime_type=mime), types.Part.from_text(text=ctx)]
        config = types.GenerateContentConfig(
            system_instruction=self.system,
            response_mime_type="application/json",
            response_schema=ImageReading,
            temperature=0.1,
        )
        for attempt in range(3):
            async with self.sem:
                t0 = time.perf_counter()
                try:
                    self.calls += 1
                    res = await self.client.aio.models.generate_content(
                        model=self.model, contents=[types.Content(role="user", parts=parts)], config=config
                    )
                    reading = (
                        res.parsed
                        if isinstance(res.parsed, ImageReading)
                        else ImageReading.model_validate_json(res.text or "")
                    )
                    log.info(
                        "image described",
                        extra={
                            "kind": reading.kind,
                            "chars": len(reading.description),
                            "ms": _ms(t0),
                            "model": self.model,
                        },
                    )
                    return reading
                except Exception as e:
                    wait = retry_after(e)
                    if wait is None or attempt == 2 or wait > self.max_wait_s:
                        raise
                    log.warning("image description rate limited: retrying", extra={"wait_s": round(wait, 1)})
            await asyncio.sleep(wait)
        raise AssertionError("unreachable")


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
