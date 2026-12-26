"""Summarizer agent: bridge transcript -> incident summary draft (Gemini) -> SRE review -> approved summary.

- Input: the `MeetingTranscript` the voice agent posts when MIVA leaves the bridge, plus the incident facts,
  timeline and initial plan from the state. All of it fenced as untrusted.
- Output: an `IncidentSummary` draft in the `meeting_summary` section with status `pending_review`. Links and
  addresses are scrubbed by code. No model: a template draft from the timeline (the SRE fills it in).
- Approval: `approve()` stores the reviewed text as written by the SRE. Who approved comes from the transport.
  Only an approved summary is ever learned from (`learning/`).
Writes only the `meeting_summary` section. Runs standalone: `await Summarizer(store).run(transcript)`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from miva_contracts import Utterance
from miva_contracts.console import SummaryForReview
from miva_contracts.incident import IncidentState, IncidentSummary, MeetingTranscript, SummarySection
from miva_contracts.untrusted import fence_untrusted
from miva_observability import get_logger

from ..state.store import StateStore
from .llm import StructuredLLM, load_prompt
from .meeting_manager import incident_facts, scrub

log = get_logger(__name__)
NAME = "summarizer"


class SummaryNotPending(RuntimeError):
    pass


def transcript_text(utterances: list[Utterance], max_chars: int) -> str:
    """One line per final utterance. Names and roles only (never addresses). Over budget: keep start and end."""
    lines = []
    for u in utterances:
        if not u.is_final or not u.text.strip():
            continue
        who = u.speaker.display_name + (f" ({u.speaker.role})" if u.speaker.role else "")
        lines.append(f"{u.ts:%H:%M:%S} {who}: {' '.join(u.text.split())[:600]}")
    text = "\n".join(lines)
    if len(text) <= max_chars:
        return text
    head, tail = text[: max_chars * 3 // 10], text[-(max_chars * 7 // 10) :]
    log.info("transcript trimmed for the summarizer", extra={"chars": len(text), "kept": max_chars})
    return f"{head.rsplit(chr(10), 1)[0]}\n[... middle of the call left out ...]\n{tail.split(chr(10), 1)[-1]}"


def build_prompt(st: IncidentState, transcript: MeetingTranscript, max_chars: int) -> str:
    plan = st.troubleshooting.plan if st.troubleshooting and st.troubleshooting.plan else None
    timeline = "\n".join(f"{e.ts:%H:%M:%S} {e.actor}: {e.event}" for e in st.timeline[-60:])
    parts = [
        "Incident facts:\n" + fence_untrusted(json.dumps(incident_facts(st), default=str), "incident", 3000),
        "Incident timeline:\n" + fence_untrusted(timeline or "(none)", "timeline", 6000),
        "Initial troubleshooting plan:\n"
        + fence_untrusted(plan.model_dump_json(include={"summary", "hypotheses"}) if plan else "(none)", "plan", 3000),
        "Call transcript:\n"
        + fence_untrusted(
            transcript_text(transcript.utterances, max_chars) or "(empty)", "transcript", max_chars + 200
        ),
    ]
    return "\n\n".join(parts)


def scrubbed(s: IncidentSummary) -> IncidentSummary:
    def one(t: str | None, n: int) -> str | None:
        return scrub(t)[:n] if t is not None else None

    clean = IncidentSummary(
        headline=one(s.headline, 160) or "Incident summary",
        what_happened=one(s.what_happened, 1500) or "-",
        impact=one(s.impact, 500) or "",
        root_cause=one(s.root_cause, 600) or None,
        resolution=one(s.resolution, 600) or None,
        what_worked=[scrub(x)[:300] for x in s.what_worked],
        follow_ups=[scrub(x)[:300] for x in s.follow_ups],
    )
    if clean != s:
        log.warning("summary scrubbed: links or addresses removed")
    return clean


def template_summary(st: IncidentState, transcript: MeetingTranscript) -> IncidentSummary:
    events = [e for e in st.timeline if e.actor != "detector"][-8:]
    sev = st.severity.label.value if st.severity else "Incident"
    return IncidentSummary(
        headline=f"{sev} {st.channel or ''}: {st.summary}".replace("  ", " ")[:160],
        what_happened=(" ".join(f"{e.ts:%H:%M} {e.event}." for e in events) or st.summary)[:1500],
        impact="",
        follow_ups=[
            f"No model was available: read the {len(transcript.utterances)}-line transcript and complete this."
        ],
    )


class Summarizer:
    name = NAME

    def __init__(self, store: StateStore, llm: StructuredLLM | None = None, *, max_chars: int = 40_000) -> None:
        self.store, self.llm, self.max_chars = store, llm, max_chars

    async def _put(self, incident_id: str, section: SummarySection) -> None:
        await self.store.put_section(incident_id, "meeting_summary", section, writer=NAME)

    async def run(self, transcript: MeetingTranscript) -> SummarySection:
        inc = transcript.incident_id
        st = await self.store.get(inc)
        if st is None:
            raise ValueError(f"unknown incident {inc}")
        prev = st.meeting_summary
        base = dict(session_id=transcript.session_id, utterances=len(transcript.utterances))
        keep = (
            {"approved": prev.approved, "reviewed_by": prev.reviewed_by, "reviewed_at": prev.reviewed_at}
            if prev
            else {}
        )
        await self._put(inc, SummarySection(status="drafting", **base, **keep))
        log.info(
            "summarizing bridge call", extra={"utterances": len(transcript.utterances), "model": self.llm is not None}
        )
        draft, source, error = None, "model", None
        if self.llm is not None and transcript.utterances:
            try:
                draft = scrubbed(
                    await self.llm.generate(
                        IncidentSummary, load_prompt(NAME), build_prompt(st, transcript, self.max_chars)
                    )
                )
            except Exception as e:  # noqa: BLE001 - fall back to the template below; the SRE still reviews it
                log.warning("summarizer model failed", exc_info=True)
                error = f"model failed: {type(e).__name__}"
        if draft is None:
            draft, source = template_summary(st, transcript), "template"
        section = SummarySection(
            status="pending_review",
            source=source,
            draft=draft,
            drafted_at=datetime.now(UTC),
            error=error,
            **base,
            **keep,
        )
        await self._put(inc, section)
        await self.store.add_timeline(
            inc, NAME, f"summary drafted ({source}) from {base['utterances']} lines: waiting for review"
        )
        log.info("summary drafted", extra={"source": source, "follow_ups": len(draft.follow_ups)})
        return section

    async def mark_failed(self, incident_id: str, error: str) -> None:
        st = await self.store.get(incident_id)
        prev = st.meeting_summary if st else None
        base = prev.model_dump(exclude={"status", "error"}) if prev else {}
        await self._put(incident_id, SummarySection(status="failed", error=error[:300], **base))
        await self.store.add_timeline(incident_id, NAME, f"no summary: {error[:200]}")
        log.warning("summary marked failed", extra={"incident_id": incident_id, "error": error[:200]})

    async def approve(self, incident_id: str, summary: IncidentSummary, reviewer: str) -> SummarySection:
        """Store the reviewed summary. `reviewer` is the transport identity (session), never model output."""
        st = await self.store.get(incident_id)
        ms = st.meeting_summary if st else None
        if ms is None or ms.status != "pending_review" or ms.draft is None:
            log.warning(
                "summary approval refused: nothing waiting for review",
                extra={"incident_id": incident_id, "summary": ms.status if ms else None},
            )
            raise SummaryNotPending(f"no summary waiting for review on {incident_id}")
        edited = summary != ms.draft
        section = ms.model_copy(
            update={
                "status": "approved",
                "approved": summary,
                "edited": edited,
                "reviewed_by": reviewer,
                "reviewed_at": datetime.now(UTC),
            }
        )
        await self._put(incident_id, section)
        await self.store.add_timeline(
            incident_id, NAME, f"summary approved by {reviewer}" + (" (edited)" if edited else "")
        )
        log.info("summary approved", extra={"incident_id": incident_id, "edited": edited, "reviewer": reviewer})
        return section

    async def record_review(self, incident_id: str, summary: IncidentSummary, reviewer: str) -> SummarySection:
        """No bridge, so no meeting summary: the details the SRE reviewed in the close review become the approved
        summary (source `review`). Refused while a meeting summary is drafting or waiting for review (that one is
        approved instead)."""
        st = await self.store.get(incident_id)
        ms = st.meeting_summary if st else None
        if ms is not None and ms.status in ("drafting", "pending_review"):
            raise SummaryNotPending(f"the meeting summary on {incident_id} is {ms.status.replace('_', ' ')}")
        now = datetime.now(UTC)
        section = SummarySection(status="approved", source="review", draft=summary, approved=summary,
                                 drafted_at=now, reviewed_by=reviewer, reviewed_at=now)  # fmt: skip
        await self._put(incident_id, section)
        await self.store.add_timeline(incident_id, NAME, f"incident details reviewed by {reviewer}")
        log.info("reviewed details recorded", extra={"incident_id": incident_id, "reviewer": reviewer})
        return section

    async def pending(self, limit: int = 200) -> list[SummaryForReview]:
        out: list[SummaryForReview] = []
        for st in await self.store.list_recent(limit):
            ms = st.meeting_summary
            if ms and ms.status == "pending_review" and ms.draft and ms.source:
                out.append(
                    SummaryForReview(
                        incident_id=st.incident_id,
                        severity=st.severity.label if st.severity else None,
                        channel=st.channel,
                        issue=st.summary,
                        source=ms.source,
                        draft=ms.draft,
                        utterances=ms.utterances,
                        drafted_at=ms.drafted_at or st.updated_at,
                    )
                )
        log.debug("summaries waiting for review", extra={"count": len(out)})
        return out
