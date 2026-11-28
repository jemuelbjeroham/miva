"""Wake-word check in code (no model). "MIVA" must START the utterance (optionally after hey/ok/okay), so
"we asked miva yesterday" or a sentence on a shared screen never wakes it. Waking grants no approval rights."""

from __future__ import annotations

import re
from dataclasses import dataclass

_PREFIX = r"(?:(?:hey|hi|ok|okay|so|um|uh)[\s,]+)?"


@dataclass(frozen=True, slots=True)
class WakeMatch:
    word: str
    query: str  # what was said after the wake word (may be empty: "MIVA?")


class WakeWordDetector:
    def __init__(self, words: list[str]) -> None:
        alts = "|".join(sorted((re.escape(w.lower()) for w in words), key=len, reverse=True))
        self._re = re.compile(rf"^\s*{_PREFIX}(?P<w>{alts})(?:'s)?\b[\s,.:!?-]*(?P<q>.*)$", re.I | re.S)

    def match(self, text: str) -> WakeMatch | None:
        m = self._re.match(text.strip().strip("\"'"))
        if not m:
            return None
        return WakeMatch(m.group("w").lower(), m.group("q").strip())


STOP_WORDS = re.compile(r"^\s*(?:miva[\s,]+)?(stop|wait|hold on|abort|cancel that)\b", re.I)


def is_stop(text: str) -> bool:
    return bool(STOP_WORDS.match(text))
