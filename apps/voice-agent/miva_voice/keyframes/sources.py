"""Frame sources for the presentation tile. All return None when nobody is sharing.

- PageCanvasSource (recommended): draws the presentation <video> onto a canvas inside the page and returns a JPEG.
  Full stream resolution, no compositing artefacts, cheap.
- PageScreenshotSource (spike / fallback): Playwright element screenshot of the presentation tile.
- ffmpeg x11grab of the virtual display is the last-resort fallback if Meet's DOM changes (not implemented).
"""

from __future__ import annotations

import base64
import io
from typing import Protocol

from PIL import Image

from ..core.clock import Clock
from ..meet.selectors import SelectorProfile
from .frames import Frame

_CANVAS_JS = """
([videoSel, presenterSel]) => {
  const vids = [...document.querySelectorAll(videoSel)].filter(v => v.videoWidth > 0);
  if (!vids.length) return null;
  const v = vids.sort((a, b) => b.videoWidth * b.videoHeight - a.videoWidth * a.videoHeight)[0];
  const c = document.createElement('canvas');
  c.width = v.videoWidth; c.height = v.videoHeight;
  c.getContext('2d').drawImage(v, 0, 0);
  const who = presenterSel ? document.querySelector(presenterSel) : null;
  return { data: c.toDataURL('image/jpeg', 0.92).split(',')[1], presenter: who ? who.textContent.trim() : null };
}
"""


class FrameSource(Protocol):
    async def grab(self) -> Frame | None: ...


class PageCanvasSource:
    def __init__(self, page, selectors: SelectorProfile, clock: Clock) -> None:
        self.page, self.sel, self.clock = page, selectors, clock

    async def grab(self) -> Frame | None:
        res = await self.page.evaluate(_CANVAS_JS, [self.sel.presentation_video, self.sel.presenter_name])
        if not res:
            return None
        img = Image.open(io.BytesIO(base64.b64decode(res["data"]))).convert("RGB")
        return Frame(img, self.clock.now(), res.get("presenter"))


class PageScreenshotSource:
    def __init__(self, page, selectors: SelectorProfile, clock: Clock) -> None:
        self.page, self.sel, self.clock = page, selectors, clock

    async def grab(self) -> Frame | None:
        tile = self.page.locator(self.sel.presentation_tile).first
        if await tile.count() == 0 or not await tile.is_visible():
            return None
        png = await tile.screenshot(type="png")
        return Frame(Image.open(io.BytesIO(png)).convert("RGB"), self.clock.now())
