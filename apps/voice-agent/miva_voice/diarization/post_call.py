"""Post-call naming: the file model diarizes the recording into anonymous labels (spk_1, spk_2, ...);
we map each label to a Meet participant by time overlap with the bot's active-speaker timeline.

Labels reset per request (and per chunk in near-live mode), so names always come from the timeline."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from miva_contracts import Speaker, Utterance

from .identity import IdentityResolver
from .roster import RosterState
from .timeline import IntervalTimeline


@dataclass(frozen=True, slots=True)
class DiarizedSegment:
    label: str  # "spk_1"
    start_s: float  # offset from the recording start
    end_s: float
    text: str


@dataclass(frozen=True, slots=True)
class LabelMatch:
    participant_id: str | None
    agreement: float  # share of the label's speech time that overlapped the chosen participant


def map_labels(
    segments: list[DiarizedSegment],
    timeline: IntervalTimeline,
    recording_start: datetime,
    *,
    min_agreement: float = 0.5,
) -> dict[str, LabelMatch]:
    votes: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    totals: dict[str, float] = defaultdict(float)
    for seg in segments:
        t0 = recording_start + timedelta(seconds=seg.start_s)
        t1 = recording_start + timedelta(seconds=seg.end_s)
        totals[seg.label] += seg.end_s - seg.start_s
        for pid, secs in timeline.activity(t0, t1).items():
            votes[seg.label][pid] += secs
    out: dict[str, LabelMatch] = {}
    taken: set[str] = set()
    # strongest labels pick first so two labels can't claim the same person
    for label in sorted(totals, key=lambda lb: totals[lb], reverse=True):
        ranked = sorted(((p, s) for p, s in votes[label].items() if p not in taken), key=lambda kv: kv[1], reverse=True)
        if ranked and totals[label] and ranked[0][1] / totals[label] >= min_agreement:
            out[label] = LabelMatch(ranked[0][0], ranked[0][1] / totals[label])
            taken.add(ranked[0][0])
        else:
            out[label] = LabelMatch(None, ranked[0][1] / totals[label] if ranked and totals[label] else 0.0)
    return out


def named_transcript(
    segments: list[DiarizedSegment],
    labels: dict[str, LabelMatch],
    roster: RosterState,
    resolver: IdentityResolver,
    recording_start: datetime,
    session_id: str,
) -> list[Utterance]:
    out = []
    for seg in segments:
        m = labels.get(seg.label)
        p = roster.get(m.participant_id) if m and m.participant_id else None
        speaker = resolver.from_participant(p) if p else Speaker(speaker_id=seg.label, display_name=seg.label)
        out.append(
            Utterance(
                ts=recording_start + timedelta(seconds=seg.start_s),
                end_ts=recording_start + timedelta(seconds=seg.end_s),
                speaker=speaker,
                text=seg.text,
                source="meet",
                session_id=session_id,
            )
        )
    return out
