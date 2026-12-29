"""Wake-word check in code (no model). "MIVA" must START a sentence of the utterance (optionally after hey/hi/hello/
ok/okay, or "I'm": the transcriber hears "Hi MIVA" as "I'm MIVA"):
the first one, or one after . ! ? (a final may hold "the restart's done. MIVA, what's next?"), so "we asked miva
yesterday" or a sentence on a shared screen never wakes it. Waking grants no approval rights."""

from __future__ import annotations

import re
from dataclasses import dataclass

_PREFIX = r"(?:(?:hey|hi|hello|ok|okay|so|um|uh|i'm|im)[\s,]+)?"


@dataclass(frozen=True, slots=True)
class WakeMatch:
    word: str
    query: str  # what was said after the wake word (may be empty: "MIVA?")
    offset: float = 0.0  # where the wake sentence starts, as a share of the utterance's text (0 = at its start)


class WakeWordDetector:
    def __init__(self, words: list[str]) -> None:
        alts = "|".join(sorted((re.escape(w.lower()) for w in words), key=len, reverse=True))
        self._re = re.compile(rf"^\s*{_PREFIX}(?P<w>{alts})(?:'s)?\b[\s,.:!?-]*(?P<q>.*)$", re.I | re.S)

    def match(self, text: str) -> WakeMatch | None:
        t = text.strip().strip("\"'")
        for start in (0, *(m.end() for m in _SENTENCE_END.finditer(t))):
            m = self._re.match(t[start:].lstrip("\"'"))
            if m:
                return WakeMatch(m.group("w").lower(), m.group("q").strip(), start / len(t) if t else 0.0)
        return None


_SENTENCE_END = re.compile(r"[.!?]+[\"')]*\s+")


STOP_WORDS = re.compile(r"^\s*(?:miva[\s,]+)?(stop|wait|hold on|abort|cancel that)\b", re.I)


def is_stop(text: str) -> bool:
    return bool(STOP_WORDS.match(text))


# Ending the meeting ends it for everyone: Live may call meet_end only when a person said so in their own words
# during this engagement. Checked in code (the model once "heard" "put that on the chat" as "end the call").
END_CALL = re.compile(
    r"\b(end|close|finish|stop|terminate|wrap up|kill)\b[^.?!]{0,30}\b(call|meeting|bridge|session)\b"
    r"|\bhang up\b|\bleave the (call|meeting)\b",
    re.IGNORECASE,
)
# A restart is approved on the SRE console anyway; this only stops Live asking for one nobody in the call asked for.
RESTART = re.compile(r"\b(re-?start|start|reboot|bounce|power[- ]cycle|cycle)\b", re.IGNORECASE)
GUARDED_TOOLS = {"meet_end": END_CALL, "request_restart": RESTART}


def person_asked_for(tool: str, said: list[str]) -> bool:
    """False only for a guarded tool nobody asked for: `said` is what people said since the wake (untrusted text,
    used only to refuse, never to start a tool)."""
    pattern = GUARDED_TOOLS.get(tool)
    return pattern is None or any(pattern.search(t) for t in said)
