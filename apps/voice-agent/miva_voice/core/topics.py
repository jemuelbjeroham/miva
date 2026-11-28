"""All bus topics in one place, so the wiring in application.py / session.py is easy to read."""

from __future__ import annotations

from .bus import Topic
from .events import (
    ActiveSpeakers,
    AudioChunk,
    KeyframeSaved,
    PartialTranscript,
    RosterSnapshot,
    ShareState,
    UtteranceEvent,
)

AUDIO_MIX: Topic[AudioChunk] = Topic("audio.mix")  # mixed meeting audio (16 kHz)
AUDIO_TRACK: Topic[AudioChunk] = Topic("audio.track")  # per remote track (page bridge only)
ACTIVE_SPEAKERS: Topic[ActiveSpeakers] = Topic("meet.active_speakers")
ROSTER: Topic[RosterSnapshot] = Topic("meet.roster")
SHARE: Topic[ShareState] = Topic("meet.share")
PARTIAL: Topic[PartialTranscript] = Topic("transcript.partial")
UTTERANCE: Topic[UtteranceEvent] = Topic("transcript.utterance")
KEYFRAME: Topic[KeyframeSaved] = Topic("keyframes.saved")
