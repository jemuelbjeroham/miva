"""When Meet's page closes under MIVA (meeting ended, tab closed), the page loops stop and the session ends.

Found in the live run: the page closed and the DOM watcher and keyframe capture retried the dead page every 150 ms
for an hour (thousands of errors), and the session never ended, so the call was never reported.
"""

from __future__ import annotations

import asyncio

from miva_voice.core.bus import EventBus
from miva_voice.core.clock import SystemClock
from miva_voice.core.pagegone import page_gone
from miva_voice.meet.dom_watcher import MeetDomWatcher
from miva_voice.meet.selectors import FAKE
from miva_voice.session import MeetingSession


class TargetClosedError(Exception):  # same name as Playwright's
    pass


class ClosedPage:
    calls = 0

    async def evaluate(self, *a, **kw):
        ClosedPage.calls += 1
        raise TargetClosedError("Page.evaluate: Target page, context or browser has been closed")


def test_page_gone_is_only_a_closed_page():
    assert page_gone(TargetClosedError("x"))
    assert page_gone(RuntimeError("Target page, context or browser has been closed"))
    assert not page_gone(RuntimeError("selector timeout"))


async def test_dom_watcher_stops_when_the_page_is_closed():
    ClosedPage.calls = 0
    watcher = MeetDomWatcher(ClosedPage(), FAKE, EventBus(), SystemClock(), poll_ms=1)  # type: ignore[arg-type]
    await asyncio.wait_for(watcher.run(), 1)  # returns instead of looping forever
    assert ClosedPage.calls == 1


async def test_the_session_ends_itself_when_the_page_closes():
    ended: list[MeetingSession] = []

    async def on_closed(s: MeetingSession) -> None:
        ended.append(s)

    s = MeetingSession(None, meet_url="https://meet.google.com/abc-defg-hij", incident_id="INC-1",  # type: ignore[arg-type]
                       on_page_closed=on_closed)  # fmt: skip
    s._page_closed()  # not active yet: nothing to end
    await asyncio.sleep(0)
    assert ended == []
    s.active = True
    s._page_closed()
    await asyncio.sleep(0)
    assert ended == [s]
