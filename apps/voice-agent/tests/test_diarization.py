from miva_contracts import SpeakerTrust
from miva_voice.core.events import Participant, RosterSnapshot
from miva_voice.diarization.attributor import SpeakerAttributor
from miva_voice.diarization.identity import IdentityResolver
from miva_voice.diarization.post_call import DiarizedSegment, map_labels, named_transcript
from miva_voice.diarization.roster import RosterState
from miva_voice.diarization.timeline import IntervalTimeline

ASHA = Participant("p-asha", "Asha Rao")
TOM = Participant("p-tom", "Tom Okafor")
GUEST = Participant("p-x", "Guest 4821")
SELF = Participant("p-self", "MIVA", is_self=True)


def roster(at, *ps):
    r = RosterState()
    r.update(RosterSnapshot(at(0), ps))
    return r


def timeline(at, spans):
    """spans: list of (start_s, end_s, {ids}); converted to time-ordered active-set snapshots."""
    edges = sorted({t for s, e, _ in spans for t in (s, e)})
    tl = IntervalTimeline()
    for t in edges:
        tl.observe(at(t), frozenset(i for s, e, ids in spans if s <= t < e for i in ids))
    return tl


def test_timeline_activity_and_concurrency(at):
    tl = timeline(at, [(0, 2, {"a"}), (1, 3, {"b"})])
    act = tl.activity(at(0), at(3))
    assert round(act["a"], 2) == 2.0 and round(act["b"], 2) == 2.0
    assert round(tl.concurrent_s(at(0), at(3)), 2) == 1.0
    assert round(tl.activity(at(1.5), at(2.5))["b"], 2) == 1.0


def test_identity_trust_levels(directory):
    restricted = IdentityResolver(directory, meeting_domain_restricted=True)
    open_call = IdentityResolver(directory, meeting_domain_restricted=False)
    assert restricted.from_participant(ASHA).trust == SpeakerTrust.MEDIUM
    assert restricted.from_participant(ASHA).role == "shift_lead"
    assert open_call.from_participant(ASHA).trust == SpeakerTrust.LOW, "open call: anyone can type 'Asha Rao'"
    g = restricted.from_participant(GUEST)
    assert g.trust == SpeakerTrust.LOW and g.role is None
    seat = restricted.from_console_seat("seat-3", "asha@example.com")
    assert seat.trust == SpeakerTrust.HIGH and seat.role == "shift_lead"


def test_alias_and_email_resolution(directory):
    r = IdentityResolver(directory, meeting_domain_restricted=True)
    assert r.from_participant(Participant("p1", "Asha")).display_name == "Asha Rao"
    s = IdentityResolver(directory).from_participant(Participant("p2", "whoever", email="tom@example.com"))
    assert s.role == "operator" and s.trust == SpeakerTrust.MEDIUM


def _attr(at, directory, spans, tracks=None, restricted=True):
    tl = timeline(at, spans)
    return SpeakerAttributor(
        tl,
        roster(at, ASHA, TOM, GUEST, SELF),
        IdentityResolver(directory, meeting_domain_restricted=restricted),
        tracks=timeline(at, tracks) if tracks is not None else None,
    )


def test_single_active_speaker_is_attributed(at, directory):
    a = _attr(at, directory, [(1.0, 3.0, {"p-asha"})]).attribute(at(1.1), at(2.9))
    assert a.speaker.display_name == "Asha Rao" and not a.overlap and a.coverage > 0.9


def test_overlap_is_unknown(at, directory):
    a = _attr(at, directory, [(1.0, 3.0, {"p-asha", "p-tom"})]).attribute(at(1.0), at(3.0))
    assert a.speaker.trust == SpeakerTrust.UNKNOWN and a.overlap


def test_brief_second_highlight_does_not_count_as_overlap(at, directory):
    a = _attr(at, directory, [(1.0, 5.0, {"p-asha"}), (4.8, 5.0, {"p-tom"})]).attribute(at(1), at(5))
    assert a.speaker.display_name == "Asha Rao" and not a.overlap


def test_concurrent_audio_tracks_force_unknown(at, directory):
    attr = _attr(at, directory, [(1.0, 3.0, {"p-asha"})], tracks=[(1.0, 3.0, {"t1"}), (1.2, 2.8, {"t2"})])
    a = attr.attribute(at(1), at(3))
    assert a.overlap and a.speaker.trust == SpeakerTrust.UNKNOWN


def test_no_highlight_is_unknown_and_self_is_ignored(at, directory):
    assert _attr(at, directory, []).attribute(at(0), at(1)).speaker.trust == SpeakerTrust.UNKNOWN
    a = _attr(at, directory, [(0, 2, {"p-self"})]).attribute(at(0), at(2))
    assert a.speaker.trust == SpeakerTrust.UNKNOWN


def test_sole_remote_participant_is_inferred_at_low_trust(at, directory):
    attr = SpeakerAttributor(
        timeline(at, []), roster(at, ASHA, SELF), IdentityResolver(directory, meeting_domain_restricted=True)
    )
    a = attr.attribute(at(0), at(2))
    assert a.speaker.display_name == "Asha Rao" and a.reason == "sole remote participant"
    assert a.speaker.trust == SpeakerTrust.LOW, "inferred identity never exceeds LOW, even on a restricted call"
    two = SpeakerAttributor(timeline(at, []), roster(at, ASHA, TOM, SELF), IdentityResolver(directory))
    assert two.attribute(at(0), at(2)).speaker.trust == SpeakerTrust.UNKNOWN, "with two others, no guessing"


def test_post_call_label_mapping(at, directory):
    tl = timeline(at, [(0, 4, {"p-asha"}), (4, 8, {"p-tom"}), (8, 10, {"p-asha"})])
    segs = [
        DiarizedSegment("spk_1", 0.2, 3.8, "Side B is short"),
        DiarizedSegment("spk_2", 4.1, 7.9, "Copying"),
        DiarizedSegment("spk_1", 8.1, 9.9, "Thanks"),
        DiarizedSegment("spk_3", 10.5, 11.0, "hm"),
    ]
    labels = map_labels(segs, tl, at(0))
    assert labels["spk_1"].participant_id == "p-asha" and labels["spk_2"].participant_id == "p-tom"
    assert labels["spk_3"].participant_id is None
    utts = named_transcript(segs, labels, roster(at, ASHA, TOM), IdentityResolver(directory), at(0), "MEET-1")
    assert [u.speaker.display_name for u in utts] == ["Asha Rao", "Tom Okafor", "Asha Rao", "spk_3"]


def test_two_labels_cannot_claim_the_same_person(at):
    tl = timeline(at, [(0, 10, {"p-asha"})])
    segs = [DiarizedSegment("spk_1", 0, 6, "a"), DiarizedSegment("spk_2", 6, 9, "b")]
    labels = map_labels(segs, tl, at(0))
    assert labels["spk_1"].participant_id == "p-asha" and labels["spk_2"].participant_id is None
