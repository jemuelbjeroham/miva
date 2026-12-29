"""Fakes for backend tests and offline runs: models, MCP tools, voice agent, Jev. No network."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from miva_contracts import ActionResult, JoinRequest, LogEvent, Side

from ..classifiers.jev_client import JevAnswers, JevError


class FakeLLM:
    """Returns a canned object per schema (or raises it, if it is an exception). Records every call.
    A list of replies is a script: one per call, in order (the last one repeats)."""

    def __init__(self, replies: dict[type, Any] | None = None) -> None:
        self.replies = replies or {}
        self.calls: list[tuple[type, str, str]] = []

    async def generate(self, schema, system: str, user: str):
        self.calls.append((schema, system, user))
        r = self.replies.get(schema)
        if isinstance(r, list):
            r = r.pop(0) if len(r) > 1 else r[0]
        if r is None:
            raise RuntimeError(f"FakeLLM has no reply for {schema.__name__}")
        if isinstance(r, BaseException):
            raise r
        return r(user) if callable(r) else r


class FakeTools:
    def __init__(self, results: dict[str, ActionResult | Callable[[dict], ActionResult]] | None = None) -> None:
        self.results = results or {}
        self.calls: list[tuple[str, str, dict]] = []

    async def call(self, tool: str, incident_id: str, args: dict[str, Any]) -> ActionResult:
        self.calls.append((tool, incident_id, args))
        r = self.results.get(tool)
        if r is None:
            return ActionResult(ok=False, tool=tool, error="not faked")
        return r(args) if callable(r) else r


class FakeCatalog(FakeTools):
    """FakeTools that also lists tool schemas (the executor's MCP endpoint)."""

    def __init__(self, schemas: dict[str, dict], results=None) -> None:
        super().__init__(results)
        self._schemas = schemas

    async def schemas(self) -> dict[str, dict]:
        return self._schemas


class FakeGateway:
    """MCP /internal/approvals: approve runs the action (canned result), reject drops it."""

    def __init__(self, approved: ActionResult | None = None) -> None:
        self.approved = approved or ActionResult(ok=True, tool="?", output={"ok": True})
        self.decisions: list[tuple[str, bool]] = []
        self.approvers: list = []  # the Speaker of each approval (who, as which approver role)

    async def approve(self, approval) -> ActionResult:
        self.decisions.append((approval.token, True))
        self.approvers.append(approval.speaker)
        return self.approved

    async def reject(self, token: str, by: str) -> bool:
        self.decisions.append((token, False))
        return True


def meeting_ok(url: str = "https://meet.google.com/abc-defg-hij") -> ActionResult:
    return ActionResult(ok=True, tool="meeting_create", output={"meet_url": url, "event_id": "evt-1"})


def phone_ok(accepted: bool = True, detail: str = "calling Lena", deduped: bool = False) -> ActionResult:
    """What MCP `phone_call` returns (the caller agent's PhoneCallResult) when the call was handed over."""
    call = {"call_id": "CALL-0000000001", "incident_id": "INC-x", "state": "calling",
            "created_at": "2026-12-04T00:00:00Z", "updated_at": "2026-12-04T00:00:00Z"}  # fmt: skip
    return ActionResult(
        ok=True, tool="phone_call", output={"accepted": accepted, "deduped": deduped, "detail": detail, "call": call}
    )


class FakeVoice:
    def __init__(self, fail: bool = False) -> None:
        self.joins: list[JoinRequest] = []
        self.fail = fail
        self.in_meet: str | None = None  # the Meet MIVA is in now (leave() = the call ended)

    async def join(self, req: JoinRequest):
        if self.fail:
            raise ConnectionError("voice agent down")
        self.joins.append(req)
        self.in_meet = req.meet_url
        return {"active": True}

    async def status(self):
        from miva_contracts import MeetingStatus

        if self.fail:
            raise ConnectionError("voice agent down")
        return MeetingStatus(active=self.in_meet is not None, meet_url=self.in_meet)

    def leave(self) -> None:
        self.in_meet = None


class FakeJev:
    """Answers each noul with a fixed probability and each choice with fixed option probabilities (unset: an even
    split over its options), or fails like the real client."""

    def __init__(
        self,
        nouls: dict[str, float] | None = None,
        error: str | None = None,
        choices: dict[str, dict[str, float]] | None = None,
    ) -> None:
        self.nouls, self.error, self.choices = nouls or {}, error, choices or {}
        self.requests: list[tuple[dict, dict]] = []

    def _answer(self, qid: str, question: dict) -> dict:
        if question.get("type") != "choice":
            return {"type": "noul", "noul": self.nouls.get(qid, 0.05)}
        options = list(question.get("criteria") or {})
        probs = self.choices.get(qid) or {o: round(1 / len(options), 4) for o in options}
        top = max(probs, key=lambda k: probs[k])
        return {"type": "choice", "choice": top, "confidence": probs[top], "probabilities": probs}

    async def ask(self, state: dict, questions: dict) -> JevAnswers:
        self.requests.append((state, questions))
        if self.error:
            raise JevError(self.error)
        return JevAnswers(model="jev-1.14.0", answers={q: self._answer(q, spec) for q, spec in questions.items()})


class Clock:
    """Settable clock for windows and rules."""

    def __init__(self, start: datetime | None = None) -> None:
        self.t = start or datetime(2026, 11, 30, 21, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.t

    def advance(self, s: float) -> datetime:
        self.t += timedelta(seconds=s)
        return self.t


def event(clock: Clock, system: str, channel: str = "CH-04", side: Side | None = Side.A, level="INFO", **attrs):
    return LogEvent(ts=clock(), system=system, channel=channel, side=side, level=level, message=system, attrs=attrs)


def transcript(
    incident_id: str, lines: list[tuple[str, str | None, str]] | None = None, *, start: datetime | None = None
):
    """A MeetingTranscript from (speaker, role, text) lines, 10 s apart."""
    from miva_contracts import Speaker, SpeakerTrust, Utterance
    from miva_contracts.incident import MeetingTranscript

    t0 = start or datetime(2026, 11, 29, 22, 5, tzinfo=UTC)
    lines = lines or [
        ("Asha", "video_engineer", "CH-04 A is black on air, the probe says the contribution feed is lost."),
        ("MIVA", None, "Side B is clean and standing by. The source feed health check shows A has no input."),
        ("Ravi", "playout_lead", "Switch CH-04 to B now, I approve."),
        ("Asha", "video_engineer", "We're on B. The fibre patch for A at the router was loose; reseated it."),
        ("Ravi", "playout_lead", "Stay on B until the morning shift checks the patch panel. Asha owns that."),
    ]
    utts = [
        Utterance(
            ts=t0 + timedelta(seconds=10 * i),
            speaker=Speaker(speaker_id=name.lower(), display_name=name, role=role, trust=SpeakerTrust.MEDIUM),
            text=text,
            source="miva" if name == "MIVA" else "meet",
            incident_id=incident_id,
        )
        for i, (name, role, text) in enumerate(lines)
    ]
    return MeetingTranscript(incident_id=incident_id, session_id="S-test", started_at=t0, utterances=utts)


class FakeTicketSystem:
    """In-memory ticket system + pager behind FakeTools: ticket_search / ticket_create / ticket_update / page_team
    behave like the MCP tools (same args, `Ticket` / `TicketList` outputs)."""

    def __init__(self) -> None:
        from miva_contracts.tickets import Ticket

        self.tickets: dict[str, Ticket] = {}
        self.pages: list[dict] = []
        self.comments: list[tuple[str, str]] = []

    def add(self, title: str, channel: str = "CH-04", incident_id: str | None = None, status: str = "open"):
        from miva_contracts.tickets import Ticket

        t = Ticket(
            id=f"T-{1001 + len(self.tickets)}",
            system="simulated",
            title=title,
            channel=channel,
            incident_id=incident_id,
            status=status,
        )
        self.tickets[t.id] = t
        return t

    def _search(self, args: dict) -> ActionResult:
        found = [
            t
            for t in self.tickets.values()
            if t.channel == args.get("channel") and (not args.get("open_only", True) or t.status == "open")
        ]
        out = {"tickets": [t.model_dump(mode="json") for t in found]}
        return ActionResult(ok=True, tool="ticket_search", output=out)

    def _create(self, args: dict) -> ActionResult:
        t = self.add(args["title"], args.get("channel"))
        keep = {k: args[k] for k in ("description", "priority", "severity", "related") if k in args}
        t = type(t).model_validate(t.model_dump() | keep)
        self.tickets[t.id] = t
        return ActionResult(ok=True, tool="ticket_create", output=t.model_dump(mode="json"))

    def _update(self, args: dict) -> ActionResult:
        self.comments.append((args["ticket_id"], args.get("comment") or ""))
        t = self.tickets[args["ticket_id"]]
        if args.get("status"):
            t = self.tickets[t.id] = t.model_copy(update={"status": args["status"]})
        return ActionResult(ok=True, tool="ticket_update", output=t.model_dump(mode="json"))

    def _page(self, args: dict) -> ActionResult:
        self.pages.append(args)
        return ActionResult(ok=True, tool="page_team", output={"page_id": f"PG-{len(self.pages)}", "delivered": True})

    def results(self) -> dict:
        return {
            "ticket_search": self._search,
            "ticket_create": self._create,
            "ticket_update": self._update,
            "page_team": self._page,
        }


def local_retriever(cfg, *, knowledge=None, incidents=None):
    """Knowledge retrieval over the local runbooks + incident memory, lexical reranker: no Neo4j, no weights."""
    from ..learning.memory import LocalIncidentMemory
    from ..rag.access import KnowledgeAccess
    from ..rag.local_index import LocalKnowledgeIndex
    from ..rag.reranker import LexicalReranker
    from ..rag.retriever import KnowledgeRetriever
    from ..rag.store import LocalKnowledgeBase

    kb = knowledge if knowledge is not None else LocalKnowledgeBase.from_dir(cfg.agents.knowledge_dir)
    index = LocalKnowledgeIndex(
        kb, incidents if incidents is not None else LocalIncidentMemory(),
        default_levels=cfg.knowledge.default_access_levels, incident_level=cfg.knowledge.incident_access_level,
    )  # fmt: skip
    return KnowledgeRetriever(
        index, LexicalReranker(cfg.knowledge.lexical_min_score), KnowledgeAccess.from_dir(cfg.policy_dir), cfg.knowledge
    )


def search_then_plan(plan, *, query: str = "contribution feed lost source", cite: str = "RB-SOURCE-001",
                     confidence: str = "high"):  # fmt: skip
    """A FakeLLM reply for TroubleshootTurn: search the documents first, then answer with `plan`, citing a document
    the search returns (so MIVA's gate lets it run: grounded and confident)."""
    from miva_contracts.incident import TroubleshootTurn

    grounded = plan.model_copy(update={"citations": [*plan.citations, cite], "confidence": confidence})

    def reply(user: str):
        if 'Search 1 "' in user:
            return TroubleshootTurn(action="plan", plan=grounded)
        return TroubleshootTurn(action="search_documents", query=query)

    return reply
