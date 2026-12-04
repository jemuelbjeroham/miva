"""Is this error the Meet page being gone (meeting ended, tab or browser closed)? Then a page loop should stop:
retrying a closed page only fills the log. No Playwright import: keyframe sources may not be a page at all."""

from __future__ import annotations


def page_gone(e: BaseException) -> bool:
    return type(e).__name__ == "TargetClosedError" or "has been closed" in str(e)[:300]
