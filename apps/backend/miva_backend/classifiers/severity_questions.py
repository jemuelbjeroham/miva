"""Every word Jev sees for severity lives here: the state built from a Signal and the four questions.

Jev answers judgments; `severity.decide` (code) turns them into SEV1..SEV4. Keep questions atomic, one judgment
each, phrased so a true answer means yes. Version this module when you change wording (it changes behaviour).
"""

from __future__ import annotations

from typing import Any

from miva_contracts import Signal

from .jev_client import noul

VERSION = "severity-q-1"

BACKGROUND = (
    "This is a simulated TV playout estate. Each channel runs two chains, side A (main) and side B (backup); "
    "viewers see whichever side is on air. Probes watch the output for black, freeze and silence. "
    "A rule-based detector raised this signal; the evidence lines are log records from the systems."
)


def build_state(signal: Signal, max_evidence: int = 8) -> dict[str, Any]:
    f = signal.facts
    state: dict[str, Any] = {
        "background": BACKGROUND,
        "channel": signal.channel or "not channel specific",
        "detector_rule": {"name": signal.detector, "what_it_detects": f.get("rule_description", "")},
        "summary": signal.summary,
        "observed_for_seconds": f.get("observed_for_s", 0),
        "evidence": [
            {
                "time": e.ts.isoformat(timespec="seconds"),
                "system": e.system,
                "side": e.side.value if e.side else None,
                "level": e.level,
                "message": e.message[:300],
                "fields": {k: v for k, v in e.attrs.items() if isinstance(v, str | int | float | bool)},
            }
            for e in signal.evidence[-max_evidence:]
        ],
    }
    if signal.side is not None:
        state["affected_side"] = signal.side.value
    if "on_air" in f:
        state["affected_side_is_on_air"] = f["on_air"]
    if "other_side_status" in f:
        state["other_side"] = {"side": f.get("other_side"), "status": f["other_side_status"]}
        if "other_side_on_air" in f:
            state["other_side"]["is_on_air"] = f["other_side_on_air"]
    return state


QUESTIONS: dict[str, dict] = {
    "on_air_impact_now": noul(
        "Are viewers seeing or hearing a fault on this channel right now?",
        true="The on-air side shows black, frozen or wrong pictures, or plays silence or wrong audio, now.",
        false="The on-air output is normal; the fault is on the backup side, in a probe, or in a file not yet airing.",
    ),
    "on_air_impact_soon": noul(
        "Will viewers see or hear a fault on this channel within the next 60 minutes if nobody acts?",
        true="Something due to air within the hour depends on the failing part, e.g. a truncated asset is next.",
        false="Nothing due to air in the next hour depends on the failing part.",
    ),
    "redundancy_lost": noul(
        "Is this channel's backup protection lost or degraded?",
        true="The side that is not on air is failing, or both sides share the fault, so a switch would not help.",
        false="The other side is healthy and could take over.",
    ),
    "monitoring_only": noul(
        "Is the fault only in the monitoring, while the programme itself is fine?",
        true="A probe reports a fault or stopped reporting, and the source and playout records show them healthy.",
        false="Source or playout records confirm the fault in the programme itself.",
    ),
}
