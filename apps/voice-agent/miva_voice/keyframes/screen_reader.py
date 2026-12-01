"""Reads a shared-screen keyframe into text (Meet chat cannot show images). Output is UNTRUSTED screen text."""

from __future__ import annotations

from typing import Protocol

from google.genai import types
from miva_config import Settings

from ..genai import generate
from ..prompts import load_prompt


class ScreenReader(Protocol):
    async def read(self, jpeg: bytes, *, mode: str, focus: str | None) -> str: ...


def screen_prompt(mode: str, focus: str | None) -> str:
    return load_prompt("screen_text").format(mode=mode, focus=f"Focus on: {focus}\n" if focus else "")


class GeminiScreenReader:
    def __init__(self, cfg: Settings) -> None:
        self.cfg = cfg

    async def read(self, jpeg: bytes, *, mode: str, focus: str | None) -> str:
        resp = await generate(
            self.cfg,
            model=self.cfg.gemini_screen_model,
            contents=[types.Part.from_bytes(data=jpeg, mime_type="image/jpeg"), screen_prompt(mode, focus)],
        )
        return (resp.text or "").strip()[:1500]
