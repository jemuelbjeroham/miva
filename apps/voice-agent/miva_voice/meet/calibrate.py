"""Selector calibration probe for a live Meet call.

Meet's tile markup is obfuscated and far larger than anything worth printing, so instead of raw HTML the probe
reports, per tile: the visible text (where the name lives), aria-labels, and every class/attribute/child change
since the last sample. Sampling once while a participant is silent and once while they talk exposes the
active-speaker indicator as the changes that only appear while talking. Read-only: it never clicks anything.
"""

from __future__ import annotations

from pathlib import Path

from playwright.async_api import Page

JS = (Path(__file__).parent / "calibrate.js").read_text()


class TileProbe:
    def __init__(self, page: Page) -> None:
        self.page = page

    async def install(self) -> None:
        await self.page.evaluate(JS)

    async def sample(self) -> list[dict]:
        """Per-tile summary; the change counts reset on every call."""
        return await self.page.evaluate("() => window.__mivaProbe()")


def format_sample(tiles: list[dict]) -> str:
    lines: list[str] = []
    for t in tiles:
        lines.append(f"tile {t['id']}")
        for x in t["texts"]:
            lines.append(f"  text   {x['el']:<28} class={x['cls']!r:<44} {x['text']!r}")
        for x in t["labels"]:
            lines.append(f"  label  {x['el']:<28} {x['label']!r}")
        for x in t["changed"]:
            lines.append(f"  change x{x['count']:<4} {x['change']}")
        if not t["changed"]:
            lines.append("  change (none)")
    return "\n".join(lines)
