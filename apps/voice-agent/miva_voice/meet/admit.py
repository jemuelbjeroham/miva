"""Auto-admit people waiting in the lobby. Only for meetings MIVA created itself (`make meet-new`, local testing).

Admitting someone is not trusting them: lobby names are untrusted, and an admitted guest's identity still goes
through IdentityResolver like everyone else's (a bare display name never reaches approval trust on its own).
"""

from __future__ import annotations

import asyncio
import logging

from playwright.async_api import Page
from playwright.async_api import TimeoutError as PwTimeout

from .selectors import SelectorProfile

log = logging.getLogger(__name__)


class AdmitWatcher:
    def __init__(self, page: Page, selectors: SelectorProfile, *, poll_s: float = 1.0) -> None:
        self.page, self.sel, self.poll_s = page, selectors, poll_s
        self.admitted = 0

    async def open_access(self, attempts: int = 3) -> bool:
        """Host only: set "Meeting access type" to Open so people join without knocking. True if it is Open now."""
        btn = self.page.locator(self.sel.host_controls).first
        try:  # the toolbar renders a moment after joining
            await btn.wait_for(state="visible", timeout=15_000)
        except PwTimeout:
            log.info("no host controls (not the host?); will click Admit instead")
            return False
        radio = self.page.locator(self.sel.access_open).first
        ok = False
        for _ in range(attempts):
            if not await radio.count() or not await radio.is_visible():
                await btn.click()  # opens the panel (a second click would close it, so only when it is not open)
            await radio.wait_for(state="attached", timeout=5000)
            await asyncio.sleep(1.0)  # the panel slides in; clicks during the animation are dropped
            if await radio.is_checked():
                ok = True
                break
            # The input is visually hidden and Meet ignores programmatic checks: click its <label> like a person.
            rid = await radio.get_attribute("id")
            target = self.page.locator(f'label[for="{rid}"]').first if rid else radio
            await target.scroll_into_view_if_needed()
            await target.click()
            await asyncio.sleep(0.5)
            if ok := await radio.is_checked():
                break
        close = self.page.locator(self.sel.panel_close).first
        if await close.count() and await close.is_visible():
            await close.click()
        log.info("meeting access set to open" if ok else "could not set meeting access to open")
        return ok

    async def step(self) -> bool:
        """Click the first visible admit control (incl. the "Admit all" confirm dialog). True if it clicked."""
        for s in self.sel.admit_buttons:
            loc = self.page.locator(s)
            for i in range(await loc.count()):
                btn = loc.nth(i)
                if await btn.is_visible():
                    await btn.click(timeout=2000)
                    self.admitted += 1
                    log.info("admitted from lobby", extra={"selector": s, "admitted_total": self.admitted})
                    return True
        return False

    async def run(self) -> None:
        try:
            await self.open_access()
        except Exception as e:  # selectors drifted; the Admit loop below still works
            log.warning("opening meeting access failed: %s", e)
        while True:
            try:
                clicked = await self.step()
            except Exception as e:  # the toast can vanish between count() and click(); try again next tick
                log.debug("admit attempt failed: %s", e)
                clicked = False
            await asyncio.sleep(0.3 if clicked else self.poll_s)  # a confirm dialog may follow "Admit all"
