"""Every word Jev sees for routing lives here: the state built from a Signal (+ T1's situation) and the questions.

Jev answers two things about the same state: which part of the chain failed (a Choice over the fault domains) and,
as its companion Noul, whether the incident shows where the fault is at all (a Choice always picks something, even
when nothing fits). `agents/router_agent.decide` (code) turns them into a domain; routing.yaml picks the team.
Version this module when you change wording (it changes behaviour).
"""

from __future__ import annotations

from typing import Any

from miva_contracts import Signal
from miva_contracts.incident import Situation

from .jev_client import choice, noul

VERSION = "routing-q-1"

BACKGROUND = (
    "This is a simulated TV playout estate. Each channel's chain runs: the source (the incoming contribution "
    "feed and its link), then playout (the playout server with its assets and playlist, then frame sync, audio "
    "processing and the encoders), then the output. Probes watch the output for black, freeze and silence and "
    "raise alarms. The incident was raised by a detector rule or reported by a person; the evidence lines are log "
    "records from the systems or what the person said."
)

DOMAIN_OPTIONS: dict[str, str] = {
    "source": (
        "The incoming contribution feed or its link into the channel is lost, frozen, degraded or carrying the "
        "wrong content, before the playout server"
    ),
    "playout": (
        "The playout chain fails: the playout server, its assets or playlist, frame sync, audio processing or the "
        "encoders, while the incoming feed is fine"
    ),
    "monitoring": (
        "The programme on air is fine and only a monitoring probe or the alerting is wrong, down or raising a "
        "false alarm"
    ),
}

QUESTIONS: dict[str, dict] = {
    "fault_domain": choice("Which part of the channel's chain has failed in this incident?", DOMAIN_OPTIONS),
    "domain_shown": noul(
        "Does this incident show which part of the channel's chain is at fault?",
        true=(
            "The report or the log lines point at a failing feed, link, playout server, asset, encoder or probe, "
            "or say the programme itself is fine"
        ),
        false=(
            "The report only says that something looks or sounds wrong on a channel, with nothing about where in "
            "the chain it starts"
        ),
    ),
}


def build_state(signal: Signal, situation: Situation | None = None, max_evidence: int = 8) -> dict[str, Any]:
    f = signal.facts
    state: dict[str, Any] = {
        "background": BACKGROUND,
        "channel": signal.channel or "not channel specific",
        "raised_by": {"name": signal.detector, "what_it_detects": f.get("rule_description", "")},
        "summary": signal.summary,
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
    if "on_air" in f:
        state["output_on_air"] = bool(f["on_air"])
    if situation is not None and situation.status == "localised" and situation.suspected_component:
        # T1 was not confident (else no question is asked): a lead, said as such, never the answer
        state["topology_lead"] = {
            "most_likely_component": situation.suspected_component,
            "component_type": situation.component_type,
            "what_the_output_probe_shows": situation.symptoms[:6],
            "how_sure_the_topology_check_is": "not sure",
        }
    return state
