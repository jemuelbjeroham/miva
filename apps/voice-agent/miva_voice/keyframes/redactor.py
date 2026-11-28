"""Redaction runs only when a frame is selected to leave the bot host (a Live question or the scribe).

`RegionBlurRedactor` blurs fixed regions (fractions of the frame), e.g. a browser bar or a terminal pane.
TODO: sensitive-text detection (emails, tokens, hostnames) needs a text detector; add as another Redactor."""

from __future__ import annotations

import asyncio
from typing import Protocol

from PIL import Image, ImageFilter


class Redactor(Protocol):
    async def redact(self, img: Image.Image) -> Image.Image: ...


class NoopRedactor:
    async def redact(self, img: Image.Image) -> Image.Image:
        return img


class RegionBlurRedactor:
    def __init__(self, regions: list[tuple[float, float, float, float]], radius: int = 24) -> None:
        self.regions, self.radius = regions, radius  # (left, top, right, bottom) as 0..1 fractions

    async def redact(self, img: Image.Image) -> Image.Image:
        return await asyncio.to_thread(self._blur, img)

    def _blur(self, img: Image.Image) -> Image.Image:
        out = img.copy()
        for l, t, r, b in self.regions:  # noqa: E741
            box = (int(l * img.width), int(t * img.height), int(r * img.width), int(b * img.height))
            out.paste(out.crop(box).filter(ImageFilter.GaussianBlur(self.radius)), box)
        return out
