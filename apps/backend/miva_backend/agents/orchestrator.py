"""Incident orchestrator: owns the state machine and hands work between agents.

Flow: signal -> voice agent speaks first -> collect context -> severity (Jev) -> router (Jev)
      -> planner (Gemini + RAG) -> executor (small model, via dispatcher) -> escalate / Meet if needed
      -> scribe (learning loop).
TODO(day3): implement with ADK (root agent + sub-agents) or an explicit async state machine calling each agent.
"""

from miva_contracts import Incident, Signal, TimelineEntry


class Orchestrator:
    def __init__(self) -> None:
        self.incidents: dict[str, Incident] = {}  # TODO: Firestore

    async def on_signal(self, signal: Signal) -> Incident:
        inc = Incident(summary=signal.summary, channel=signal.channel, signal_ids=[signal.id])
        inc.timeline.append(TimelineEntry(actor="monitor", event=f"signal {signal.detector}"))
        self.incidents[inc.id] = inc
        # TODO: notify voice agent to speak first; then run severity + router in the background
        return inc
