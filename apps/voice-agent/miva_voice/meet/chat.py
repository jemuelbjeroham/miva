"""Mirror key facts into Meet chat (people can read what MIVA said)."""

from __future__ import annotations

from playwright.async_api import Page

from .selectors import SelectorProfile


class MeetChat:
    def __init__(self, page: Page, selectors: SelectorProfile) -> None:
        self.page, self.sel = page, selectors

    async def send(self, text: str) -> None:
        box = self.page.locator(self.sel.chat_input).first
        if not await box.count() or not await box.is_visible():
            await self.page.locator(self.sel.chat_open).first.click()
            await box.wait_for(timeout=5000)
        await box.fill(text[:500])
        await box.press("Enter")
