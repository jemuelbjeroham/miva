"""Join / leave flow. Uses accessible text and aria labels where possible (more stable than CSS classes)."""

from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urlparse

from playwright.async_api import Page
from playwright.async_api import TimeoutError as PwTimeout

from .selectors import SelectorProfile

log = logging.getLogger(__name__)


class JoinError(RuntimeError):
    pass


NEW_MEETING_URL = "https://meet.google.com/new"
_MEETING = re.compile(r"^https://meet\.google\.com/([a-z]{3}-[a-z]{4}-[a-z]{3})(?:[/?#]|$)")


def meeting_link(url: str) -> str | None:
    """Clean meeting link (no query string) if `url` is a Meet meeting page, else None."""
    m = _MEETING.match(url)
    return f"https://meet.google.com/{m.group(1)}" if m else None


async def create_meeting(page: Page, timeout_s: float = 30.0) -> str:
    """Create a meeting as the signed-in account (meet.google.com/new redirects to a fresh code)."""
    await page.goto(NEW_MEETING_URL, wait_until="domcontentloaded")
    try:
        await page.wait_for_url(lambda u: meeting_link(u) is not None, timeout=timeout_s * 1000)
    except PwTimeout as e:
        if "accounts.google.com" in page.url:
            raise JoinError("not signed in: run `make meet-signin` first") from e
        raise JoinError(f"Meet did not create a meeting (ended up at {page.url})") from e
    link = meeting_link(page.url)
    assert link
    log.info("meeting created", extra={"meet_url": link})
    return link


def validate_meet_url(url: str, selectors: SelectorProfile) -> str:
    u = urlparse(url)
    if u.scheme not in ("https", "http") or u.hostname not in selectors.allowed_hosts:
        raise JoinError(f"refusing to join '{url}': host must be one of {selectors.allowed_hosts}")
    if selectors.name == "meet" and u.scheme != "https":
        raise JoinError("Meet URLs must be https")
    return url


class JoinFlow:
    def __init__(self, page: Page, selectors: SelectorProfile, timeout_s: float = 60.0) -> None:
        self.page, self.sel, self.timeout_ms = page, selectors, int(timeout_s * 1000)

    async def join(self, url: str) -> None:
        await self.page.goto(validate_meet_url(url, self.sel), wait_until="domcontentloaded")
        await self._click_any(self.sel.dismiss_buttons, timeout_ms=2000)
        cam = self.page.locator(self.sel.camera_off).first
        if await cam.count():
            await cam.click()
        if not await self._click_any(self.sel.join_buttons, timeout_ms=self.timeout_ms // 2):
            raise JoinError("no join button found (signed out? meeting ended? selectors need calibrating?)")
        try:
            await self.page.locator(self.sel.in_call).first.wait_for(timeout=self.timeout_ms)
        except PwTimeout as e:
            raise JoinError("not admitted to the call in time") from e
        log.info("joined meeting", extra={"meet_url": url})

    async def leave(self) -> None:
        btn = self.page.locator(self.sel.leave).first
        if await btn.count():
            await btn.click()
        log.info("left meeting")

    async def _click_any(self, selectors: tuple[str, ...], timeout_ms: int) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout_ms / 1000
        while asyncio.get_running_loop().time() < deadline:
            for s in selectors:
                loc = self.page.locator(s).first
                if await loc.count() and await loc.is_visible():
                    await loc.click()
                    return True
            await asyncio.sleep(0.25)
        return False
