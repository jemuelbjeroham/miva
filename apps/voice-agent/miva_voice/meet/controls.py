"""In-call host controls MIVA drives in the Meet UI: invite someone by email, end the call for everyone."""

from __future__ import annotations

import asyncio
import logging

from playwright.async_api import Page

from .selectors import SelectorProfile

log = logging.getLogger(__name__)


class MeetControlError(RuntimeError):
    pass


class MeetControls:
    def __init__(self, page: Page, selectors: SelectorProfile, timeout_s: float = 8.0) -> None:
        self.page, self.sel, self.timeout_ms = page, selectors, int(timeout_s * 1000)

    async def add_participant(self, email: str) -> str:
        """People panel -> Add people -> type the address -> pick it -> Send email (Meet emails a join link)."""
        p, s = self.page, self.sel
        add = p.locator(s.add_people).first
        if not await add.count() or not await add.is_visible():
            await p.locator(s.people_open).first.click()
        await add.wait_for(timeout=self.timeout_ms)
        await add.click()
        box = p.locator(s.invite_input).first
        await box.wait_for(timeout=self.timeout_ms)
        await box.fill(email)
        result = p.locator(s.invite_result).filter(has_text=email).first
        try:
            await result.wait_for(timeout=self.timeout_ms)
        except Exception as e:
            raise MeetControlError(f"Meet did not offer {email} as an invitee") from e
        await result.click()
        send = p.locator(s.invite_send).first
        await send.wait_for(timeout=self.timeout_ms)
        await send.click()
        return f"Meet emailed an invite to {email}; they can join without knocking"

    async def end_meeting(self, prompt_wait_s: float = 3.0) -> str:
        """Leave as host and pick "end the call for everyone" when Meet offers it.

        Meet only offers it while others are in the call; alone, "Leave call" simply leaves (the call is over).
        """
        await self.page.locator(self.sel.leave).first.click()
        deadline = asyncio.get_running_loop().time() + prompt_wait_s
        while asyncio.get_running_loop().time() < deadline:
            for sel in self.sel.end_for_all:
                btn = self.page.locator(sel).first
                if await btn.count() and await btn.is_visible():
                    await btn.click()
                    return "ended the call for everyone"
            await asyncio.sleep(0.2)
        log.warning("no 'end for everyone' option appeared after Leave call; MIVA only left")
        return "left the call; Meet offered no 'end for everyone' option (MIVA may have been alone)"
