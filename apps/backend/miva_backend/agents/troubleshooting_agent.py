"""Troubleshooting agent: evidence (code) + supporting documents on request -> a plan, or findings only
(`models.troubleshooting`: OpenAI first, Gemini fallback).

- Evidence, gathered by code before the model runs (`agents/evidence.py`): recent channel logs, and the 5 most
  similar past incidents (vector top 10 -> cross-encoder rerank -> top 5) with their work notes and resolution.
- Supporting documents: the model asks for them (`TroubleshootTurn.action = search_documents`, with a query). Code
  runs the search (vector top 10 over document text, image descriptions and tables -> rerank -> top 5, with the
  images and tables of the matched sections) and hands the result back. At most `max_doc_searches` (2) per plan:
  enforced here, not in the prompt; a request past the cap is refused and the model must answer.
- Not enough supporting documents: if the model searched and nothing relevant came back (every search under the
  relevance floor), code does not accept a plan: it posts FINDINGS ONLY (what was found, what could not be found).
  The model is also told to answer with findings itself in that case. Findings go in the incident's shared state
  (`troubleshooting.status = "findings"`): the bridge agent, the SRE and operator consoles all read it, and the
  executor has nothing to run.
- Checked by code: plan tools must exist in policies/actions.yaml (unknown names dropped), citations must be ids
  that were provided (past incidents, documents returned by the searches).
- Known issue (no model): T1 is confident and a past incident the learning loop recorded is the same issue (same
  system + rule or symptom, any channel; `miva_contracts.knowledge.same_issue`) with a recorded fix: the plan is that
  fix on THIS channel, citing the past incident. Tried first; its actions still wait for approval.
- Actions are backed, checked in code (`_gate`): a step that changes the estate (restart_pod) on a system must be
  for the system T1 localised (a playout runbook never restarts the playout for an encoder fault), and backed by an
  approved runbook that covers that system or a learned incident whose fix it was. Otherwise findings only: MIVA has
  not learned that fix yet, and a person asks for it (the bridge's `request_restart` -> `asked_restart`).
- No model: one search by code with the incident's issue; a low-confidence plan from the best runbook's numbered
  steps, else findings from the evidence.
- Advisory only: it never calls a tool that changes anything. Writes only the `troubleshooting` section.
- Re-plan: when the executor hands back, `replan(incident_id)` writes the next revision from fresh evidence plus
  what the executor already ran (same search budget). No model: no re-plan.
Runs standalone: `await TroubleshootingAgent(...).run(incident_id)`; `advise(text, channel)` answers someone who
asks to troubleshoot an issue (chat / voice) without opening an incident.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import uuid4

from miva_contracts import IncidentStatus
from miva_contracts.incident import (
    DocSearchNote,
    ExecutionSection,
    Hypothesis,
    IncidentState,
    TroubleshootAdvice,
    TroubleshootingFindings,
    TroubleshootingPlan,
    TroubleshootingSection,
    TroubleshootStep,
    TroubleshootTurn,
)
from miva_contracts.knowledge import same_issue
from miva_contracts.retrieval import DocumentSearchResult, RetrievedIncident, SearchStats
from miva_contracts.untrusted import fence_untrusted
from miva_observability import get_logger

from ..rag.context import incidents_text, search_text
from ..state.store import StateStore
from .evidence import Evidence, EvidenceGatherer, incident_query
from .llm import StructuredLLM, load_prompt
from .meeting_manager import incident_facts

log = get_logger(__name__)
NAME = "troubleshooting_agent"
ACTION_TOOLS = frozenset({"restart_pod"})  # steps that change the estate: backed by a runbook or a learned fix
POD_TOOLS = frozenset({"check_pod_status", "restart_pod"})  # steps aimed at one system's pods (a runbook's own system)
SYSTEMS = ("source", "playout", "frame_sync", "audio", "encoder", "probe", "link")  # miva_contracts.estate.System


def _log_line(e) -> str:
    side = f" {e.side.value}" if e.side else ""
    attrs = " ".join(f"{k}={v}" for k, v in list(e.attrs.items())[:8])
    return f"{e.ts:%H:%M:%S} {e.system}{side} {e.level} {e.message[:200]} {attrs}"


def build_prompt(st: IncidentState, ev: Evidence, tools: set[str]) -> str:
    past = incidents_text(ev.past)
    if ev.past_error:
        past += f"\n(the past incident search failed: {ev.past_error})"
    parts = [
        "Incident facts:\n" + fence_untrusted(json.dumps(incident_facts(st), default=str), "incident", 3000),
        "Recent channel logs:\n" + fence_untrusted("\n".join(_log_line(e) for e in ev.logs) or "(none)", "logs", 9000),
        "Similar past incidents (the 5 most relevant after reranking; each with its work notes and resolution):\n"
        + fence_untrusted(past, "past_incidents", 12000),
        "Allowed tools (exact names): " + ", ".join(sorted(tools)),
    ]
    return "\n\n".join(parts)


def searches_prompt(searches: list[DocumentSearchResult], left: int, cap: int) -> str:
    parts = []
    if searches:
        body = "\n\n".join(search_text(i, r) for i, r in enumerate(searches, 1))
        parts.append("Supporting documents you searched for:\n" + fence_untrusted(body, "documents", 14000))
    if left > 0:
        parts.append(f"Document searches left: {left} of {cap}.")
    else:
        parts.append(
            f"Document searches left: 0 of {cap}. You cannot search again: answer now with action 'plan' or 'findings'."
        )
    return "\n\n".join(parts)


def execution_text(ex: ExecutionSection) -> str:
    """What the executor already did, as the model sees it on a re-plan (outputs are tool text: UNTRUSTED)."""
    lines = []
    for r in ex.steps:
        line = f"{r.n}. [{r.status}] {r.action}" + (f" (tool {r.tool})" if r.tool else "")
        if r.observation:
            line += f"\n   observed: {r.observation}"
        if r.error:
            line += f"\n   error: {r.error}"
        if r.output and r.status in ("done", "unexpected", "failed"):
            line += f"\n   output: {r.output[:400]}"
        lines.append(line)
    return "\n".join(lines)


def known_ids(ev: Evidence, searches: list[DocumentSearchResult]) -> set[str]:
    return {p.incident_id for p in ev.past} | {d.document_id for s in searches for d in s.hits}


def check_plan(plan: TroubleshootingPlan, known: set[str], tools: set[str]) -> TroubleshootingPlan:
    """Deterministic post-checks: no invented tools, no invented citations, steps renumbered."""
    bad_tools = [s.tool for s in plan.steps if s.tool and s.tool not in tools]
    bad_cites = [c for c in plan.citations if c not in known]
    if bad_tools or bad_cites:
        log.warning("plan corrected", extra={"unknown_tools": bad_tools, "unknown_citations": bad_cites})
    steps = [
        s.model_copy(update={"n": i, "tool": s.tool if s.tool in tools else None}) for i, s in enumerate(plan.steps, 1)
    ]
    return plan.model_copy(update={"steps": steps, "citations": [c for c in plan.citations if c in known]})


def note_of(r: DocumentSearchResult) -> DocSearchNote:
    return DocSearchNote(
        query=r.query[:300], documents=[d.document_id for d in r.hits], best_score=r.stats.best_score,
        sufficient=r.sufficient, reason=(r.reason or None) and r.reason[:300],
    )  # fmt: skip


def missing_lines(searches: list[DocumentSearchResult]) -> list[str]:
    return [f'no supporting document for "{s.query[:120]}": {s.reason or "nothing relevant"}'[:300]
            for s in searches if not s.sufficient]  # fmt: skip


def check_findings(f: TroubleshootingFindings, known: set[str], searches: list[DocumentSearchResult]):
    """Citations only from what was provided; every search that found nothing is listed as not found."""
    said = " ".join(f.not_found)
    missing = [
        f'no supporting document for "{s.query[:120]}": {s.reason or "nothing relevant"}'[:300]
        for s in searches
        if not s.sufficient and s.query[:40] not in said
    ]
    return f.model_copy(
        update={"citations": [c for c in f.citations if c in known], "not_found": (f.not_found + missing)[:6]}
    )


def findings_from_plan(
    plan: TroubleshootingPlan,
    searches: list[DocumentSearchResult],
    why: str | None = None,
    extra_missing=(),
    known: set[str] | frozenset[str] = frozenset(),
) -> TroubleshootingFindings:
    """A plan MIVA may not act on (no supporting document, or not confident): code keeps what it found and posts
    findings only. Nothing runs until a person asks."""
    found = [f"{h.cause} ({h.likelihood}): {'; '.join(h.evidence)}"[:300] for h in plan.hypotheses][:8]
    head = why or "Not enough supporting documents to troubleshoot from, so no plan was posted."
    return TroubleshootingFindings(
        summary=(head + " " + plan.summary)[:600],
        findings=found or [plan.summary[:300]],
        not_found=[*extra_missing, *missing_lines(searches)][:6],
        citations=[c for c in plan.citations if c in {d.document_id for s in searches for d in s.hits} | set(known)][
            :10
        ],
    )


_NUM = re.compile(r"(?<!\S)(\d{1,2})\.\s+")


def numbered_steps(text: str) -> list[str]:
    """A runbook's numbered steps (1. ... 2. ...), whether on their own lines or run together in one chunk."""
    marks, want = [], 1
    for m in _NUM.finditer(text):
        if int(m.group(1)) == want:
            marks.append(m)
            want += 1
    steps = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[m.end() : end].strip()
        body = body.split("\n\n", 1)[0] if i + 1 == len(marks) else body  # the last step ends at the paragraph
        steps.append(" ".join(body.split()))
    return [s for s in steps if s][:12]


def plan_from_runbook(
    doc_id: str, title: str, body: str, tools: set[str], *, summary: str, confidence: str, cause: str,
    evidence: list[str],
) -> TroubleshootingPlan | None:  # fmt: skip
    lines = numbered_steps(body)
    steps = [
        TroubleshootStep(
            n=i,
            action=line[:300],
            tool=next((t for t in sorted(tools) if f"({t}" in line), None),
            why=f"From runbook {doc_id}",
        )  # fmt: skip
        for i, line in enumerate(lines, 1)
    ]
    if not steps:
        return None
    return TroubleshootingPlan(
        summary=summary[:600],
        hypotheses=[
            Hypothesis(
                cause=cause[:300],
                likelihood="high" if confidence == "high" else "medium",
                evidence=[e[:300] for e in evidence[:8]],
            )
        ],  # fmt: skip
        steps=steps,
        citations=[doc_id],
        confidence=confidence,  # type: ignore[arg-type]
    )


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def learned_fixes(p: RetrievedIncident) -> list[tuple[str, str]]:
    """(tool, system) the learning loop recorded as the fix ("fix:restart_pod:encoder" tags, code-built)."""
    out = []
    for t in p.tags:
        parts = t.split(":")
        if len(parts) == 3 and parts[0] == "fix" and parts[1] and parts[2]:
            out.append((parts[1], parts[2]))
    return out


def known_issue(
    st: IncidentState, past: list[RetrievedIncident]
) -> tuple[RetrievedIncident, list[tuple[str, str]]] | None:
    """A learned incident that is the same issue as this one (`same_issue`: the system T1 localised + the rule or a
    symptom; the channel never counts) and has a recorded fix. Code only."""
    sit = st.situation
    if sit is None or sit.status != "localised" or not sit.confident or not sit.component_type:
        return None
    rule = st.detection.rule_id if st.detection else None
    for p in past:
        fx = [f for f in learned_fixes(p) if f[1] == sit.component_type]
        if fx and same_issue([sit.component_type], sit.symptoms, rule, p.systems, p.symptoms, p.rule_id):
            return p, fx
    return None


def step_systems(text: str) -> set[str]:
    """The estate systems a step's words name ("frame sync" or "frame_sync")."""
    t = text.lower().replace("frame sync", "frame_sync")
    return {x for x in SYSTEMS if re.search(rf"\b{x}\b", t)}


def wrong_system(plan: TroubleshootingPlan, component: str | None, tools: frozenset[str] = ACTION_TOOLS) -> list[str]:
    """Steps (with one of `tools`) aimed at another system than the one T1 localised (e.g. a playout runbook's
    restart for an encoder fault). Empty when T1 named no component."""
    if not component:
        return []
    return [
        f"{s.tool} {'/'.join(sorted(sy))}"
        for s in plan.steps
        if s.tool in tools and (sy := step_systems(s.action)) and component not in sy
    ]


def unbacked_actions(
    plan: TroubleshootingPlan, searches: list[DocumentSearchResult], past: list[RetrievedIncident]
) -> list[str]:
    """Action steps nothing MIVA learned or was given backs: a cited learned incident whose recorded fix was this
    tool on this system, or a cited approved runbook that covers the system. Code only."""
    cited = set(plan.citations)
    runbooks = [d for s in searches for d in s.hits if d.document_id in cited and d.doc_type == "runbook"]
    fixes = {f for p in past if p.incident_id in cited for f in learned_fixes(p)}
    out = []
    for s in plan.steps:
        if s.tool not in ACTION_TOOLS:
            continue
        for system in sorted(step_systems(s.action)) or ["(no system named)"]:
            covered = any(system in f"{d.title} {' '.join(h.text for h in d.hits)}".lower() for d in runbooks)
            if (s.tool, system) not in fixes and not covered:
                out.append(f"{s.tool} {system}")
    return out


def plan_from_request(st: IncidentState, system: str, by: str) -> TroubleshootingPlan:
    """A person asked MIVA to restart a system (on the bridge): a plan of that, on this incident's channel, built by
    code. The restart still waits for Approve on the SRE console; once it ran, the learning loop learns it as the
    fix."""
    ch = st.channel or "the channel"
    who = by.split(":", 1)[-1] or "a person"
    steps = [
        TroubleshootStep(n=1, action=f"Check the {system} pods on {ch} (check_pod_status)", tool="check_pod_status",
                         why=f"See the {system} state before acting"),
        TroubleshootStep(n=2, action=f"Restart the {system} on {ch} (restart_pod)", tool="restart_pod",
                         why=f"Asked for by a person ({who})", expected=f"{ch} output clean again"),
        TroubleshootStep(n=3, action=f"Confirm {ch} is clean on the multiviewer", tool=None,
                         why="A person confirms the picture and sound"),
    ]  # fmt: skip
    return TroubleshootingPlan(
        summary=f"Asked for on {ch}: restart the {system}. MIVA has no learned fix for this issue yet; once it "
        "works, the learning loop records it.",
        hypotheses=[Hypothesis(cause=f"{system} fault on {ch}", likelihood="medium",
                               evidence=[_clip(x, 300) for x in (st.situation.reasons[:4] if st.situation else [])])],
        steps=steps,
        citations=[],
        confidence="medium",
    )  # fmt: skip


def plan_from_known_issue(st: IncidentState, p: RetrievedIncident, fx: list[tuple[str, str]]) -> TroubleshootingPlan:
    """The fix that worked last time, on THIS channel. Each step names its system once (the executor fills the
    channel from the incident and the system from the step's words, never from a model)."""
    sit = st.situation
    assert sit is not None
    ch, was = st.channel or sit.channel or "the channel", p.channel or "another channel"
    system = fx[0][1]
    steps = [TroubleshootStep(n=1, action=f"Check the {system} pods on {ch} (check_pod_status)",
                              tool="check_pod_status", why=f"See the {system} state before acting")]  # fmt: skip
    for tool, _sys in fx[:3]:
        steps.append(TroubleshootStep(
            n=len(steps) + 1, action=f"{tool.replace('_pod', '').capitalize()} the {system} on {ch} ({tool})",
            tool=tool, why=f"It fixed the same issue on {was} ({p.incident_id})",
            expected=f"{ch} output clean again",
        ))  # fmt: skip
    steps.append(TroubleshootStep(n=len(steps) + 1, action=f"Confirm {ch} is clean on the multiviewer", tool=None,
                                  why="A person confirms the picture and sound"))  # fmt: skip
    sym = ", ".join(s.replace("_", " ") for s in sit.symptoms) or "the same symptoms"
    return TroubleshootingPlan(
        summary=_clip(
            f"Known issue: same as {p.incident_id} on {was} ({p.short_description}). This time on {ch}: "
            f"{sit.suspected_component} ({sym}). Last time {fx[0][0]} {system} fixed it.",
            600,
        ),
        hypotheses=[
            Hypothesis(
                cause=_clip(f"{system} fault on {ch}, as in {p.incident_id} on {was}", 300),
                likelihood="high",
                evidence=[
                    _clip(x, 300)
                    for x in [
                        *sit.reasons[:4],
                        f"past incident {p.incident_id}: {p.resolution or 'fixed by ' + fx[0][0]}",
                    ]
                ],
            )
        ],  # fmt: skip
        steps=steps,
        citations=[p.incident_id],
        confidence="high",
    )


def situation_query(st: IncidentState) -> str:
    """T1's localisation in words: what the runbook for it would be about."""
    sit = st.situation
    assert sit is not None
    parts = [*sit.symptoms, sit.component_type or "", sit.fault_domain.value if sit.fault_domain else ""]
    rule = f" ({st.detection.rule_id})" if st.detection else ""
    return " ".join(p.replace("_", " ") for p in parts if p) + f". {st.summary}{rule}"


def evidence_findings(ev: Evidence, searches: list[DocumentSearchResult], why: str) -> TroubleshootingFindings:
    """No model (or the model failed) and no runbook: what the evidence itself shows, built by code."""
    found = []
    bad = [e for e in ev.logs if e.level != "INFO"]
    if bad:
        found.append(f"{len(bad)} warning / error log lines; latest: " + _log_line(bad[-1])[:220])
    for p in ev.past[:3]:
        found.append(f"similar past incident {p.incident_id}: {p.short_description[:120]}; resolved by: "
                     f"{(p.resolution or 'no resolution recorded')[:120]}"[:300])  # fmt: skip
    if not found:
        found.append(f"{len(ev.logs)} recent log lines, none above INFO; no similar past incident")
    return TroubleshootingFindings(
        summary=f"No plan: {why}. These are the findings so far."[:600],
        findings=found[:8],
        not_found=missing_lines(searches)[:6] or ["no supporting runbook above the relevance floor"],
        citations=[p.incident_id for p in ev.past[:3]],
    )


@dataclass
class Decision:
    plan: TroubleshootingPlan | None = None
    findings: TroubleshootingFindings | None = None
    source: str = "model"  # model | runbook | evidence
    searches: list[DocumentSearchResult] = field(default_factory=list)
    error: str | None = None

    @property
    def notes(self) -> list[DocSearchNote]:
        return [note_of(s) for s in self.searches][:4]


class TroubleshootingAgent:
    name = NAME

    def __init__(
        self,
        store: StateStore,
        gatherer: EvidenceGatherer,
        tools: set[str],
        *,
        llm: StructuredLLM | None = None,
        max_doc_searches: int = 2,
        images_to_model: int = 3,
    ) -> None:
        self.store, self.gatherer, self.tools, self.llm = store, gatherer, tools, llm
        self.max_searches, self.images_to_model = max(0, max_doc_searches), images_to_model

    @property
    def _sees_images(self) -> bool:
        return self.images_to_model > 0 and bool(getattr(self.llm, "accepts_images", False))

    async def _put(self, incident_id: str, section: TroubleshootingSection) -> None:
        await self.store.put_section(incident_id, "troubleshooting", section, writer=NAME)

    # ------------------------------------------------------------------ searching
    async def _search(self, query: str, doc_types: list[str] | None = None) -> DocumentSearchResult:
        try:
            r = await self.gatherer.search_documents(query, with_images=self._sees_images, doc_types=doc_types)
        except Exception as e:  # noqa: BLE001 - a failed search counts as "nothing found", with the reason
            log.warning("document search failed", extra={"error": repr(e)[:300]})
            r = DocumentSearchResult(
                query=query[:1000], sufficient=False, reason=f"the document search failed ({type(e).__name__})",
                stats=SearchStats(candidates=0, reranker="none", min_score=0.0),
            )  # fmt: skip
        log.info(
            "document search for troubleshooting",
            extra={"documents": [d.document_id for d in r.hits], "sufficient": r.sufficient,
                   "best_score": r.stats.best_score},
        )  # fmt: skip
        return r

    def _images(self, searches: list[DocumentSearchResult]) -> list[tuple[bytes, str]]:
        out = []
        for s in searches:
            for d in s.hits:
                for im in d.images:
                    if im.data_b64 and len(out) < self.images_to_model:
                        out.append((base64.b64decode(im.data_b64), im.mime))
        return out

    async def _generate(self, user: str, images: list[tuple[bytes, str]]) -> TroubleshootTurn:
        assert self.llm is not None
        if images:
            return await self.llm.generate(TroubleshootTurn, load_prompt(NAME), user, images=images)  # type: ignore[call-arg]
        return await self.llm.generate(TroubleshootTurn, load_prompt(NAME), user)

    # ------------------------------------------------------------------ deciding
    async def _decide(self, st: IncidentState, ev: Evidence, extra: list[str]) -> Decision:
        if self.llm is None:
            return await self._decide_without_model(st, ev, "no model available")
        base = "\n\n".join([build_prompt(st, ev, self.tools), *extra])
        searches: list[DocumentSearchResult] = []
        turn: TroubleshootTurn | None = None
        refused = 0
        for _ in range(self.max_searches + 2):  # every search, plus one answer, plus one refused request
            left = self.max_searches - len(searches)
            user = base + "\n\n" + searches_prompt(searches, left, self.max_searches)
            turn = await self._generate(user, self._images(searches) if self._sees_images else [])
            if turn.action != "search_documents":
                break
            query = (turn.query or "").strip()
            if left > 0 and len(query) >= 3:
                searches.append(await self._search(query))
                continue
            refused += 1
            log.warning("document search refused", extra={"cap": self.max_searches, "used": len(searches),
                                                          "empty_query": len(query) < 3})  # fmt: skip
            turn = None
        known = known_ids(ev, searches)
        d = Decision(searches=searches)
        if turn is None or turn.action == "search_documents":
            raise RuntimeError("the model kept asking for searches past the cap")
        if turn.action == "plan" and turn.plan is not None:
            plan = check_plan(turn.plan, known, self.tools)
            if searches and not any(s.sufficient for s in searches):
                log.warning("plan refused: every document search came back without a relevant document")
                d.findings = findings_from_plan(plan, searches, known=known)
            else:
                d.plan = plan
        elif turn.action == "findings" and turn.findings is not None:
            d.findings = check_findings(turn.findings, known, searches)
        else:
            raise RuntimeError(f"the model answered '{turn.action}' without its content")
        log.info(
            "troubleshooting decided",
            extra={"outcome": "plan" if d.plan else "findings", "searches": len(searches), "refused": refused,
                   "sufficient_searches": sum(s.sufficient for s in searches)},
        )  # fmt: skip
        return d

    async def _decide_without_model(self, st: IncidentState, ev: Evidence, why: str) -> Decision:
        """Deterministic: one search with the incident's own words; a runbook's steps, else findings."""
        search = await self._search(incident_query(st)) if self.max_searches > 0 else None
        searches = [search] if search else []
        for d in search.hits if search else []:
            if d.doc_type != "runbook":
                continue
            body = await self.gatherer.document_body(d.document_id) or "\n".join(h.text for h in d.hits)
            plan = plan_from_runbook(
                d.document_id, d.title, body, self.tools, confidence="low", cause=d.title, evidence=[st.summary],
                summary=f"No model available: steps from runbook {d.document_id} ({d.title}).",
            )  # fmt: skip
            if plan is not None:
                return Decision(plan=plan, source="runbook", searches=searches)
        return Decision(findings=evidence_findings(ev, searches, why), source="evidence", searches=searches)

    async def _decide_safely(self, st: IncidentState, ev: Evidence, extra: list[str]) -> Decision:
        try:
            return await self._decide(st, ev, extra)
        except Exception as e:  # noqa: BLE001 - fall back to the deterministic path below
            log.warning("troubleshooting model failed", exc_info=True)
            d = await self._decide_without_model(st, ev, f"the model failed ({type(e).__name__})")
            d.error = f"model failed: {type(e).__name__}"
            return d

    # ------------------------------------------------------------------ entry points
    async def run(self, incident_id: str) -> TroubleshootingSection:
        st = await self.store.get(incident_id)
        if st is None:
            raise ValueError(f"unknown incident {incident_id}")
        await self._put(incident_id, TroubleshootingSection(status="gathering"))
        log.info("troubleshooting started", extra={"model": self.llm is not None, "max_searches": self.max_searches})
        ev = await self.gatherer.gather(st)
        d = (
            self._from_known_issue(st, ev)
            or await self._from_situation(st, ev)
            or await self._decide_safely(st, ev, [])
        )
        return await self._post(incident_id, self._gate(st, ev, d), ev, revision=0)

    def _from_known_issue(self, st: IncidentState, ev: Evidence) -> Decision | None:
        """The learning loop already knows this issue (from any channel) and what fixed it: the plan is that fix on
        this channel, with no model call. Its actions still wait for a person's approval on the console."""
        hit = known_issue(st, ev.past)
        if hit is None or not {"check_pod_status", *(t for t, _ in hit[1])} <= self.tools:
            return None
        p, fx = hit
        log.info("plan from a learned incident, no model", extra={"same_as": p.incident_id, "was": p.channel,
                                                                  "fix": [f"{t}:{s}" for t, s in fx]})  # fmt: skip
        return Decision(plan=plan_from_known_issue(st, p, fx), source="incident")

    async def _from_situation(self, st: IncidentState, ev: Evidence) -> Decision | None:
        """T1 is confident and an approved runbook covers what it localised: the plan comes from that runbook, with
        no model call (T3 is for new or uncertain cases). None: go on to the model."""
        sit = st.situation
        if sit is None or not sit.confident or sit.status != "localised" or self.max_searches <= 0:
            return None
        search = await self._search(situation_query(st), doc_types=["runbook"])
        for d in search.hits:
            body = await self.gatherer.document_body(d.document_id) or "\n".join(h.text for h in d.hits)
            plan = plan_from_runbook(
                d.document_id, d.title, body, self.tools, confidence="high",
                cause=f"{d.title} (at {sit.suspected_component or 'a component T1 could not name'})",
                evidence=[*sit.reasons, *sit.evidence_refs[:3]],
                summary=f"T1 localised the fault to {sit.suspected_component} ({sit.fault_domain.value if
                         sit.fault_domain else '?'}, confidence {sit.confidence:.2f}); steps from approved runbook "
                        f"{d.document_id} ({d.title}).",
            )  # fmt: skip
            if plan is not None and (off := wrong_system(plan, sit.component_type, POD_TOOLS)):
                log.info("runbook skipped: its actions are for another system",
                         extra={"runbook": d.document_id, "suspect": sit.component_type, "steps": off})  # fmt: skip
                continue
            if plan is not None:
                log.info("plan from T1 + runbook, no model", extra={"runbook": d.document_id,
                                                                     "suspect": sit.suspected_component})  # fmt: skip
                return Decision(plan=plan, source="runbook", searches=[search])
        log.info(
            "T1 confident but no approved runbook matched: the model plans", extra={"best": search.stats.best_score}
        )
        return None

    def _gate(self, st: IncidentState, ev: Evidence, d: Decision) -> Decision:
        """MIVA acts only when it knows: a plan is posted ready to run (actions still need approval) only when it is
        backed by an approved runbook or a past incident it retrieved, AND MIVA is confident (T1 confident, or the
        plan's own confidence is high). Otherwise: findings only; nothing runs until a person asks."""
        if d.plan is None:
            return d
        sit = st.situation
        docs = {x.document_id for s in d.searches if s.sufficient for x in s.hits}
        grounded = bool(set(d.plan.citations) & (docs | {p.incident_id for p in ev.past}))
        confident = bool(sit and sit.confident) or d.plan.confidence == "high"
        localised = sit.component_type if sit and sit.status == "localised" else None
        off, unbacked = wrong_system(d.plan, localised), unbacked_actions(d.plan, d.searches, ev.past)
        if grounded and confident and not off and not unbacked:
            return d
        why, missing = [], []
        if off:
            why.append(f"its actions are for another system than the {localised} T1 localised ({', '.join(off)})")
        if unbacked:
            why.append(f"MIVA has not learned {', '.join(unbacked)} for this issue yet (no approved runbook or "
                       "learned incident backs it): ask MIVA for it if you decide to")  # fmt: skip
            missing.append(f"an approved runbook or a learned fix for {', '.join(unbacked)}")
        if not grounded:
            why.append("no approved runbook or similar past incident supports a plan")
            missing.append("an approved runbook or past incident resolution for this fault")
        if not confident:
            t1 = f"T1 {sit.status}, confidence {sit.confidence:.2f}" if sit else "no T1 localisation"
            why.append(f"not confident enough to act ({t1}; plan confidence {d.plan.confidence})")
        log.warning("plan held back: findings only", extra={"grounded": grounded, "confident": confident,
                                                             "wrong_system": off, "unbacked": unbacked})  # fmt: skip
        d.findings = findings_from_plan(
            d.plan,
            d.searches,
            f"No action taken: {' and '.join(why)}. Findings so far.",
            missing,
            known={p.incident_id for p in ev.past},
        )
        d.plan = None
        return d

    async def _post(
        self, incident_id: str, d: Decision, ev: Evidence, *, revision: int, reason: str | None = None
    ) -> TroubleshootingSection:
        evidence = {**ev.counts(), "doc_searches": len(d.searches),
                    "documents": len({x.document_id for s in d.searches for x in s.hits})}  # fmt: skip
        common = dict(evidence=evidence, searches=d.notes, error=d.error, revision=revision,
                      replan_reason=reason and reason[:600])  # fmt: skip
        if d.plan is not None:
            section = TroubleshootingSection(status="ready", plan=d.plan, **common)
            await self._put(incident_id, section)
            label = f"plan revision {revision}" if revision else "initial plan"
            await self.store.add_timeline(
                incident_id, NAME,
                f"{label} posted: {len(d.plan.steps)} steps, confidence {d.plan.confidence}"
                + (f" ({reason[:120]})" if reason else ""),
            )  # fmt: skip
            log.info(
                "plan posted",
                extra={"source": d.source, "steps": len(d.plan.steps), "confidence": d.plan.confidence,
                       "citations": d.plan.citations, "revision": revision},
            )  # fmt: skip
            return section
        assert d.findings is not None
        section = TroubleshootingSection(status="findings", findings=d.findings, **common)
        await self._put(incident_id, section)
        await self.store.add_timeline(
            incident_id, NAME,
            f"no plan: not enough supporting documents; findings posted ({len(d.findings.findings)} found, "
            f"{len(d.findings.not_found)} not found)",
        )  # fmt: skip
        log.warning(
            "findings posted instead of a plan",
            extra={"source": d.source, "findings": len(d.findings.findings), "not_found": len(d.findings.not_found),
                   "searches": len(d.searches), "revision": revision},
        )  # fmt: skip
        return section

    async def asked_restart(self, incident_id: str, system: str, by: str) -> TroubleshootingSection:
        """A person asked for a restart: the next plan revision is that (code-built, no model, no gate: the person
        decided; the restart itself still waits for Approve on the SRE console)."""
        st = await self.store.get(incident_id)
        if st is None:
            raise ValueError(f"unknown incident {incident_id}")
        prev = st.troubleshooting
        revision = prev.revision + 1 if prev is not None else 0
        log.info("plan asked for by a person", extra={"system": system, "by": by, "revision": revision})
        d = Decision(plan=plan_from_request(st, system, by), source="asked")
        return await self._post(incident_id, d, Evidence(), revision=revision, reason=f"asked: restart the {system}")

    async def replan(self, incident_id: str) -> TroubleshootingSection:
        """The executor handed back: write the next revision of the plan (fresh evidence + what already ran)."""
        st = await self.store.get(incident_id)
        if st is None:
            raise ValueError(f"unknown incident {incident_id}")
        prev, ex = st.troubleshooting, st.execution
        if prev is None or prev.plan is None or ex is None:
            return TroubleshootingSection(status="failed", error="nothing to re-plan")
        reason = ex.reason or f"execution {ex.status}"
        if self.llm is None:
            await self.store.add_timeline(incident_id, NAME, "no re-plan: no model available")
            log.warning("re-plan skipped: no model")
            return TroubleshootingSection(status="failed", error="no model to re-plan")
        ev = await self.gatherer.gather(st)
        extra = [
            "Previous plan:\n" + fence_untrusted(prev.plan.summary, "previous_plan", 800),
            "What the executor already ran (in order):\n" + fence_untrusted(execution_text(ex), "executed_steps", 6000),
            f"Why it handed back: {reason}",
            "Write the next plan: do not repeat checks that already answered; start from what they showed.",
        ]
        try:
            d = await self._decide(st, ev, extra)
        except Exception as e:  # noqa: BLE001 - keep the previous plan; a person takes over
            log.warning("re-plan failed", exc_info=True)
            await self.store.add_timeline(incident_id, NAME, f"re-plan failed: {type(e).__name__}")
            return TroubleshootingSection(status="failed", error=f"model failed: {type(e).__name__}")
        return await self._post(incident_id, self._gate(st, ev, d), ev, revision=prev.revision + 1, reason=reason)

    async def advise(self, text: str, channel: str | None = None) -> TroubleshootAdvice:
        """Someone asked to troubleshoot an issue: same evidence, searches and checks, nothing written anywhere."""
        log.info("troubleshooting advice asked", extra={"chars": len(text), "channel": channel})
        t = datetime.now(UTC)
        st = IncidentState(
            incident_id=f"ASK-{uuid4().hex[:8]}",
            version=1,
            opened_at=t,
            updated_at=t,
            status=IncidentStatus.DETECTED,
            channel=channel,
            summary=text[:500],
        )
        ev = await self.gatherer.gather(st)
        d = await self._decide_safely(st, ev, [])
        source = {"model": "model", "runbook": "runbook"}.get(d.source, "none") if d.plan else "none"
        log.info("advice given", extra={"source": source, "findings": d.findings is not None, **ev.counts()})
        return TroubleshootAdvice(
            plan=d.plan,
            source=source,  # type: ignore[arg-type]
            findings=d.findings,
            searches=d.notes,
            evidence=ev.counts(),
            past_incidents=[p.incident_id for p in ev.past],
        )
