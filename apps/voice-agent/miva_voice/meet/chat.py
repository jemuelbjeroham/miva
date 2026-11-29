"""Meet chat: post MIVA's messages and read what participants typed (read text is UNTRUSTED)."""

from __future__ import annotations

from miva_contracts import ChatMessage
from playwright.async_api import Page

from .selectors import SelectorProfile

CHUNK = 500  # Meet chat messages stay readable (and under Meet's limit) at this size

_READ_JS = """
(s) => [...document.querySelectorAll(s.message)].map(m => {
  const textEl = s.text ? m.querySelector(s.text) : null;
  const group = s.group ? m.closest(s.group) : null;
  const header = group && s.header ? group.querySelector(s.header) : null;
  const timeEl = group && s.time ? group.querySelector(s.time) : null;
  const time = timeEl ? timeEl.innerText.trim() : '';
  // Header = sender name + time; the bot's own messages show only the time.
  const raw = header ? header.innerText : '';
  const sender = (time ? raw.split(time).join(' ') : raw).replace(/\\s+/g, ' ').trim();
  return { id: m.getAttribute('data-message-id') || '', sender, text: (textEl || m).innerText.trim(), time };
}).filter(x => x.id && x.text)
"""


def chunks(text: str, size: int = CHUNK) -> list[str]:
    """Split on line breaks where possible so each chat message stays whole and readable."""
    out: list[str] = []
    cur = ""
    for line in text.strip().splitlines() or [""]:
        while len(line) > size:  # one very long line: hard-wrap
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:size])
            line = line[size:]
        if cur and len(cur) + 1 + len(line) > size:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur.strip():
        out.append(cur)
    return out


class MeetChat:
    def __init__(self, page: Page, selectors: SelectorProfile, self_name: str = "MIVA") -> None:
        self.page, self.sel, self.self_name = page, selectors, self_name

    async def _open(self) -> None:
        box = self.page.locator(self.sel.chat_input).first
        if not await box.count() or not await box.is_visible():
            await self.page.locator(self.sel.chat_open).first.click()
            await box.wait_for(timeout=5000)

    async def send(self, text: str, max_messages: int = 8) -> str:
        """Post `text` (split into readable chunks). Returns exactly what was posted."""
        await self._open()
        box = self.page.locator(self.sel.chat_input).first
        parts = chunks(text)[:max_messages]
        for part in parts:
            await box.fill(part)
            await box.press("Enter")
        return "\n".join(parts)

    async def read(self, limit: int = 20) -> list[ChatMessage]:
        await self._open()  # Meet only renders messages while the chat panel is open
        rows = await self.page.evaluate(
            _READ_JS,
            {
                "message": self.sel.chat_message,
                "text": self.sel.chat_message_text,
                "group": self.sel.chat_group,
                "header": self.sel.chat_group_header,
                "time": self.sel.chat_time,
            },
        )
        msgs = [
            ChatMessage(id=r["id"], sender=r["sender"] or self.self_name, text=r["text"], time_label=r["time"] or None)
            for r in rows
        ]
        return msgs[-limit:] if limit > 0 else []
