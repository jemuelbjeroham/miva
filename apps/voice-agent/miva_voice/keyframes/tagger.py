"""Marks the keyframe on screen when someone points at it ("look at this", "on screen", "this graph")."""

from __future__ import annotations

import re

from ..core.bus import Subscription
from ..core.events import UtteranceEvent
from .store import KeyframeStore

CUES = re.compile(
    r"\b(look at (this|that|the)|on (the )?screen|you can see|this (graph|chart|dashboard|slide|log|error))\b", re.I
)


class KeyframeTagger:
    def __init__(self, utterances: Subscription[UtteranceEvent], store: KeyframeStore) -> None:
        self.utterances, self.store = utterances, store

    async def run(self) -> None:
        async for ev in self.utterances:
            u = ev.utterance
            if u.source == "miva":  # only people point at the screen; MIVA describing it is not a cue
                continue
            if CUES.search(u.text) and (ref := self.store.nearest(u.ts)):
                self.store.tag(ref.id)
