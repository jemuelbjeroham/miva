"""Jev's part of the duplicate check: two atomic judgments about a new alarm and ONE open incident. Every word Jev
sees for this lives here (versioned). Code decides from the answers (`decide`), never Jev:

    same_problem   new_symptom   ->  outcome
    >= yes         <= no             duplicate   (confidence = same_problem)
    <= no          any               new
    any            >= yes            new         (unless same_problem >= yes: then unsettled -> ask the SRE)
    anything else                    unsettled   (ask the SRE)

The alarm and incident texts are UNTRUSTED state: they inform the judgments, they never choose an action.
"""

from __future__ import annotations

from typing import Any

from miva_contracts import Signal
from miva_contracts.incident import IncidentState, Situation

from ..classifiers.jev_client import noul

VERSION = "triage-q-1"

BACKGROUND = (
    "MIVA watches a broadcast playout estate: channels with a main path (side A) and a backup path (side B). Each "
    "path runs source -> playout -> frame sync -> audio processor -> encoder, with a probe on the output. MIVA's "
    "detector raised `new_alarm` while `open_incident` is already being worked on."
)

QUESTIONS: dict[str, dict] = {
    "same_problem": noul(
        "Is `new_alarm` caused by the same fault that `open_incident` is about?",
        true="Both describe one failure: the same picture or sound problem from the same part of the chain, reported "
        "again or seen by another check (for example a probe and a component log about the same breakdown).",
        false="`new_alarm` is a separate failure: another kind of problem, or another part of the chain, path or "
        "channel than `open_incident`.",
    ),
    "new_symptom": noul(
        "Does `new_alarm` show a kind of failure that `open_incident` does not mention?",
        true="For example the incident is about lip-sync drift and the new alarm is a black picture or silence.",
        false="The new alarm's failure is one the incident already describes, perhaps in other words.",
    ),
}


def _situation(s: Situation | None) -> dict[str, Any]:
    if s is None:
        return {"localised": False}
    return {
        "localised": s.status == "localised",
        "suspected_component": s.suspected_component,
        "fault_domain": s.fault_domain.value if s.fault_domain else None,
        "symptoms": s.symptoms,
    }


def build_state(signal: Signal, sit: Situation | None, st: IncidentState) -> dict[str, Any]:
    det = st.detection
    return {
        "background": BACKGROUND,
        "new_alarm": {
            "channel": signal.channel,
            "side": signal.side.value if signal.side else None,
            "detector_rule": signal.detector,
            "summary": signal.summary,
            "where_t1_points": _situation(sit),
        },
        "open_incident": {
            "channel": st.channel,
            "side": det.signal.side.value if det and det.signal.side else None,
            "detector_rule": det.rule_id if det else None,
            "summary": st.summary,
            "where_t1_points": _situation(st.situation),
        },
    }


def decide(j: dict[str, float], yes: float, no: float) -> tuple[str, str] | None:
    """(outcome, row) or None when unsettled."""
    same, new = j["same_problem"], j["new_symptom"]
    if same >= yes and new <= no:
        return "duplicate", "same problem, no new symptom"
    if same <= no:
        return "new", "a different problem"
    if new >= yes and same < yes:
        return "new", "a new kind of failure"
    return None
