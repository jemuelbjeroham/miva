"""Polls Meet's DOM for the roster and the active-speaker highlight (medium-trust diarization signal)."""

from __future__ import annotations

import asyncio
import logging

from playwright.async_api import Page

from ..core.bus import EventBus
from ..core.clock import Clock
from ..core.events import ActiveSpeakers, Participant, RosterSnapshot
from ..core.pagegone import page_gone
from ..core.topics import ACTIVE_SPEAKERS, ROSTER
from .selectors import SelectorProfile

log = logging.getLogger(__name__)

_JS = """
(s) => {
  // Activity tracker: last time (ms) each tile's level indicator changed. Installed once per page.
  if (s.activity && !window.__mivaActivity) {
    const last = window.__mivaActivity = new Map();
    new MutationObserver((records) => {
      for (const r of records) {
        const el = r.target.nodeType === 1 ? r.target : r.target.parentElement;
        if (!el || !el.closest(s.activity)) continue;
        const tile = el.closest(s.tile);
        if (tile) last.set(tile.getAttribute(s.idAttr), performance.now());
      }
    }).observe(document.documentElement, { subtree: true, attributes: true, childList: true, characterData: true });
  }
  const last = window.__mivaActivity, now = performance.now();
  return [...document.querySelectorAll(s.tile)].map(t => {
    const id = t.getAttribute(s.idAttr);
    // Only this tile's own elements: Meet can nest a tile inside another (e.g. the self view floating over the
    // main speaker), and the outer tile must not inherit the inner one's name, self marker or activity.
    const own = (sel) => !!sel && [...t.querySelectorAll(sel)].find(e => e.closest(s.tile) === t);
    const nameEl = own(s.name);
    const has = (sel) => !!sel && (t.matches(sel) || !!own(sel));
    const active = !!last && last.has(id) && now - last.get(id) < s.holdMs;
    return { id, name: nameEl ? nameEl.textContent.trim() : '',
             speaking: has(s.speaking) || active, self: has(s.self), presenting: has(s.presenting) };
  }).filter(x => x.id);
}
"""


class MeetDomWatcher:
    def __init__(
        self,
        page: Page,
        selectors: SelectorProfile,
        bus: EventBus,
        clock: Clock,
        *,
        poll_ms: int = 150,
        roster_every_s: float = 2.0,
    ) -> None:
        self.page, self.sel, self.bus, self.clock = page, selectors, bus, clock
        self.poll_s, self.roster_every = poll_ms / 1000, roster_every_s
        self._args = {
            "tile": selectors.tile,
            "idAttr": selectors.tile_id_attr,
            "name": selectors.tile_name,
            "speaking": selectors.tile_speaking,
            "self": selectors.tile_self,
            "presenting": selectors.tile_presenting,
            "activity": selectors.tile_speaking_activity,
            "holdMs": selectors.speaking_hold_ms,
        }
        self._last_roster: tuple[Participant, ...] = ()
        self._last_roster_mono = -1e9

    async def snapshot(self) -> list[dict]:
        return await self.page.evaluate(_JS, self._args)

    async def step(self) -> None:
        tiles = await self.snapshot()
        now = self.clock.now()
        participants = tuple(
            Participant(t["id"], t["name"], is_self=t["self"], presenting=t["presenting"]) for t in tiles
        )
        mono = self.clock.monotonic()
        if participants != self._last_roster or mono - self._last_roster_mono >= self.roster_every:
            self._last_roster, self._last_roster_mono = participants, mono
            self.bus.publish(ROSTER, RosterSnapshot(now, participants))
        speaking = frozenset(t["id"] for t in tiles if t["speaking"] and not t["self"])
        self.bus.publish(ACTIVE_SPEAKERS, ActiveSpeakers(now, speaking))

    async def run(self) -> None:
        while True:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if page_gone(e):
                    log.warning("dom watcher stopped: the meeting page is closed")
                    return
                log.exception("dom watcher step failed")
            await asyncio.sleep(self.poll_s)
