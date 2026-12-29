"""MIVA backend: the FastAPI app that connects every component (built in `application.BackendApp`).

Endpoints
- POST /ingest, /ingest/batch           <- simulator logs; rule-based detector -> incident controller
- GET  /incidents                       -> recent incident states
- GET  /incidents/{id}[/state]          -> live incident state (`?since=<version>` -> 204 when unchanged)
- POST /sre/alerts/{id}/ack             <- SRE console acknowledges a critical alert
- GET  /detector/rules                  -> current rule set
- POST /detector/rules/proposals        <- rule change request from chat / voice -> pending proposal + dry run
- GET  /detector/rules/proposals        -> proposals (applying one needs the approval pipeline: TODO)
- POST /changes                         <- a deploy / config change / maintenance window on a component (service token):
                                           T1 correlates incidents with it; maintenance suppresses its alarms
- GET  /topology                        -> the topology T1 is using (version, channels, components, probes)
- POST /troubleshoot                     <- someone asks to troubleshoot an issue -> plan, or findings only
- POST /knowledge/search/incidents       <- past incidents: vector top 10 -> rerank -> top 5 + work notes, resolution
- POST /knowledge/search/documents       <- documents: vector top 10 -> rerank -> top 5 + their images and tables
                                           (service token; `caller` = the MCP endpoint / "system", sets access levels)
- POST /meetings/roster                <- voice agent: who is on the bridge now (changes + heartbeat; ended)
- POST /calls/events                   <- caller agent: an on-call phone call's progress -> timeline + activity
- POST /meetings/transcript             <- voice agent, when MIVA leaves a bridge -> summarizer (202)
- GET  /sre/triage?limit=               -> TriageNotice list, newest first: what the duplicate check and the watcher
                                           decided (ignored as a duplicate, opened, asked, mitigated, relapsed, ...)
- POST /sre/triage/{id}                 <- the SRE's button (raise_ticket | same | new | dismiss); who: the session
- GET  /sre/summaries                   -> meeting summaries waiting for review
- POST /sre/summaries/{id}              <- SRE approves the summary (as drafted or edited)
- POST /incidents/{id}/close            <- close: learn (issue + approved summary + metadata) and archive
- GET  /sre/close-reviews               -> incidents MIVA asks to close after a fix held, and those under monitoring
- POST /sre/close-reviews/{id}          <- the SRE's Close (incident + ticket, learned) or Monitor, edited details
- POST /incidents/{id}/close-via-miva   <- MCP close_incident (SRE console agent, approved on the console)
- POST /incidents/actions               <- MCP server: an action a person approved for MIVA -> on its incident
- POST /incidents/{id}/close-review     <- MCP request_close (MIVA on the bridge): the close review card on the console
- POST /incidents/{id}/execution/resume <- MCP resume_plan: ask again for the step whose approval expired / was rejected
- POST /incidents/{id}/execution/restart <- MCP request_restart: a person on the bridge asked for a restart (next plan
  revision; the restart waits for Approve on the SRE console)
- WS   /events                          -> ConsoleEvent / AlertEvent frames (consoles, voice agent)

Operator desk (MCP operator tools and the voice agent's console session; bearer MEET_BOT_TOKEN when set):
- GET  /operator/voice-context?channel=  -> OperatorVoiceContext: open incidents, tickets, health per channel
- POST /operator/reports                -> the operator's ticket form -> severity -> incident -> ticket (deduped)
- POST /operator/oncall                 -> page the on-call person of the owning team (once per channel / window)
- POST /operator/bridge                 -> bridge for the channel's open incident (never a second one)
- GET  /channels/{channel}/logs         -> recent log lines from the detector window (UNTRUSTED messages)
- POST /sre/approvals/{token}           <- Approve / Reject on the SRE console (HITL) -> MCP /internal/approvals

Operator wall (the operator console; the multiviewer's sources joined with MIVA's incidents and logs):
- GET  /sre/overview?range=1h|24h|7d     -> SreSnapshot: incidents, bridges, waiting approvals, channels, KPIs
- GET  /operator/overview?layout=        -> OperatorSnapshot: seat, multiviewer link, layout(s), live bridges
- GET  /operator/sources                 -> SourceState list (alarms carry the open incident on their channel)
- GET  /operator/sources/{id}            -> SourceDetail: lip-sync / loudness history, the channel's recent log lines
- WS   /operator/sources/stream          -> SourceStreamFrame every multiviewer tick

Remediation, handoff and the live view (SRE console):
- POST /sre/reports                     <- report_incident (SRE voice / chat) -> Jev severity -> incident flow
- POST /handoff                         <- handoff tool: Jev router -> troubleshooting agent | executor
- GET  /incidents/{id}/brief            -> IncidentLiveBrief: plan + execution progress for MIVA on the bridge
- GET  /activity?limit=&incident_id=    -> MIVA activity, newest first
- WS   /activity/stream                 -> backlog (oldest first), then each new ActivityItem as it happens
- GET  /phone/events?limit=             -> the paired phone's events the listener heard (newest first) + its status
- WS   /phone/events/stream             -> PhoneEventFrame: the backlog as `event` frames (oldest first), then live
- POST /phone/calls/frames              <- PhoneCallFrame[] from miva-wss (service): calls + live transcripts
- GET  /phone/calls                     -> PhoneCallFeed: the latest calls MIVA was on, with their transcripts
- WS   /phone/calls/stream              -> PhoneCallFrame: each call's state and transcript turns as they change
- POST /phone/calls/{id}/owner-reply    PhoneOwnerDecision (Take / Busy) -> miva-wss, as the signed-in user
- GET  /phone/controls                  PhoneControls: the phone's Bluetooth link + MIVA's auto-answer switch
- POST /phone/controls/bluetooth        PhoneBluetoothAction (connect / disconnect), as the signed-in user
- POST /phone/controls/auto-answer      PhoneAutoAnswerChange (on / off) -> miva-wss, as the signed-in user
- POST /sre/executor/approvals/{token}  <- Approve / Reject an executor action from the console's live view
                                           (only tokens the executor is waiting on; approver = the console seat)

Console chat conversations (the voice agent's chat session writes; the consoles list, rename, delete and close):
- POST   /conversations                      <- chat started (service token): new conversation id
- POST   /conversations/{id}/turns           <- turns of the chat (service token)
- GET    /conversations/{id}/context         -> compacted summary + recent turns for the chat model (service token)
- GET    /conversations/{id}                 -> header + latest turns (opened again)
- GET    /conversations?console=sre|operator -> the console's conversations widget (newest first)
- PATCH  /conversations/{id}                 <- rename
- DELETE /conversations/{id}                 <- delete (turns and summary)
- POST   /conversations/{id}/close           <- closed: compaction_agent folds it and writes the description

Identity: there is no sign-in yet, so acknowledgements, reviews, closes and rule requests are recorded as
"console:unverified". The voice agent's transcript post carries the shared bearer token (MEET_BOT_TOKEN) when set.
When auth lands, the identity comes from the session here, never from the request body.

Run: uv run --package miva-backend uvicorn miva_backend.main:app --port 8000
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from miva_config import settings
from miva_contracts import ActionResult, LogEvent, Speaker, SpeakerTrust
from miva_contracts.auth import (
    AuthConfig,
    LoginRequest,
    PasswordChange,
    Principal,
    SessionInfo,
    UserCreate,
    UserProfile,
    UserUpdate,
    WsTicket,
    WsTicketRequest,
)
from miva_contracts.call_audio import CallDeskResult, OwnerReply
from miva_contracts.caller import PhoneCallEvent
from miva_contracts.console import (
    ActionRecord,
    ActionRecorded,
    ActivityItem,
    ApprovalDecision,
    CloseDecision,
    CloseIncidentRequest,
    CloseOutcome,
    CloseReviewItem,
    CloseReviewRequest,
    CloseReviewRequestOutcome,
    ConsoleEvent,
    DismissAllResult,
    MivaCloseRequest,
    OperatorSnapshot,
    PhoneAutoAnswerChange,
    PhoneBluetoothAction,
    PhoneCallFeed,
    PhoneCallFrame,
    PhoneControls,
    PhoneEventFeed,
    PhoneEventFrame,
    PhoneOwnerDecision,
    RestartOutcome,
    RestartRequest,
    ResumePlanOutcome,
    ResumePlanRequest,
    SourceDetail,
    SourceState,
    SourceStreamFrame,
    SreSnapshot,
    SummaryDecision,
    SummaryForReview,
    TimeRange,
    TriageDecision,
    TriageNotice,
    UserActivity,
)
from miva_contracts.context import ContextPack, ContextRequest
from miva_contracts.conversations import (
    CONVERSATION_ID_PATTERN,
    ConsoleKind,
    ConversationContext,
    ConversationDetail,
    ConversationInfo,
    ConversationTurns,
    NewConversation,
    RenameConversation,
)
from miva_contracts.handoff import HandoffRequest, HandoffResult
from miva_contracts.incident import (
    AlertSection,
    BridgeRoster,
    Change,
    IncidentLiveBrief,
    IncidentReport,
    IncidentReportOutcome,
    IncidentState,
    MeetingTranscript,
    RuleChangeProposal,
    RuleSet,
    SummarySection,
    TroubleshootAdvice,
    TroubleshootRequest,
)
from miva_contracts.operator import (
    BridgeRequest,
    BridgeResult,
    ChannelLogs,
    OnCallPageRequest,
    OnCallPageResult,
    OperatorReport,
    OperatorVoiceContext,
    ReportOutcome,
)
from miva_contracts.retrieval import (
    DocumentSearchRequest,
    DocumentSearchResult,
    IncidentSearchRequest,
    IncidentSearchResult,
)
from miva_contracts.tickets import CHANNEL_PATTERN
from miva_observability import Observability, get_logger
from pydantic import BaseModel, Field

from .agents.summarizer import SummaryNotPending
from .application import BackendApp
from .approvals import console_seat
from .auth.middleware import AuthMiddleware
from .auth.service import AuthError
from .conversations.service import UnknownConversation
from .detector.rule_editor import RuleEditorUnavailable
from .orchestrator.controller import CloseRefused
from .state.brief import incident_brief
from .state.store import UnknownIncident
from .triage.desk import TriageError, revertible

log = get_logger(__name__)
UNVERIFIED = "console:unverified"
ConvId = Annotated[str, Path(pattern=CONVERSATION_ID_PATTERN)]


class IngestResult(BaseModel):
    incidents: list[str]
    merged: list[str] = Field(default_factory=list)


class RuleRequest(BaseModel):
    text: str = Field(min_length=3, max_length=1000)


def create_app(make_backend: Callable[[], BackendApp] = BackendApp, *, observability: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if observability:
            async with Observability("backend"), make_backend() as backend:
                app.state.backend = backend
                yield
        else:
            async with make_backend() as backend:
                app.state.backend = backend
                yield

    app = FastAPI(title="MIVA backend", lifespan=lifespan)
    # Who is calling: a console session (cookie), a MIVA service (bearer token, maybe acting for a user), or nobody.
    # Deny by default (auth/middleware.py). CORS wraps it, so a refusal still reaches the console with CORS headers.
    app.add_middleware(AuthMiddleware, backend=lambda: getattr(app.state, "backend", None))
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings().ui_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "Accept", "traceparent", "X-CSRF-Token"],
    )

    def be(request: Request) -> BackendApp:
        return request.app.state.backend

    def principal(request: Request) -> Principal:
        p = getattr(request.state, "principal", None)
        if p is None:
            raise HTTPException(401, "sign in first")
        return p

    def who(request: Request) -> str:
        """How the acting person is named in timelines, tickets and decisions (from the session, never a body)."""
        p = principal(request)
        return UNVERIFIED if p.user_id == UNVERIFIED else p.seat

    def speaker(request: Request) -> Speaker:
        """The approver for the MCP dispatcher: the signed-in user, approving as their role's approver role."""
        p = principal(request)
        backend = be(request)
        if p.user_id == UNVERIFIED:
            return console_seat("console:sre", backend.cfg.operator.sre_console_role)
        role = backend.access_policy.approver_role(p.role)
        if role is None:
            raise HTTPException(403, "your role can't approve actions")
        return Speaker(speaker_id=f"user:{p.username}", display_name=p.seat, role=role, trust=SpeakerTrust.HIGH)

    def _auth(request: Request):
        a = be(request).auth
        if a is None:
            raise HTTPException(503, "sign-in is not configured")
        return a

    def _set_session(resp: Response, request: Request, s) -> None:
        cfg = be(request).cfg.auth
        resp.set_cookie(cfg.cookie_name, s.id, max_age=int(cfg.session_ttl_s), httponly=True, samesite="lax",
                        secure=cfg.cookie_secure, path="/")  # fmt: skip

    # ------------------------------------------------------------------ sign-in
    @app.get("/auth/config")
    async def auth_config(request: Request) -> AuthConfig:
        return _auth(request).config()

    @app.post("/auth/login")
    async def auth_login(body: LoginRequest, request: Request, response: Response) -> SessionInfo:
        a = _auth(request)
        try:
            s, u = await a.login(body.username, body.password)
        except AuthError as e:
            raise HTTPException(e.status, str(e)) from None
        _set_session(response, request, s)
        return a.info(s, u)

    @app.get("/auth/me")
    async def auth_me(request: Request) -> SessionInfo:
        a = _auth(request)
        s = getattr(request.state, "session", None)
        found = await a.session_user(s.id) if s is not None else None
        if found is None:
            raise HTTPException(401, "sign in first")
        return a.info(*found)

    @app.post("/auth/logout", status_code=204)
    async def auth_logout(request: Request, response: Response) -> None:
        s = getattr(request.state, "session", None)
        await _auth(request).logout(s.id if s else None, getattr(request.state, "principal", None))
        response.delete_cookie(be(request).cfg.auth.cookie_name, path="/")

    @app.post("/auth/password", status_code=204)
    async def auth_password(body: PasswordChange, request: Request) -> None:
        a = _auth(request)
        s = getattr(request.state, "session", None)
        found = await a.session_user(s.id) if s is not None else None
        if found is None:
            raise HTTPException(401, "sign in first")
        try:
            await a.change_password(found[1], body.current, body.new)
        except AuthError as e:
            raise HTTPException(e.status, str(e)) from None

    @app.post("/auth/ws-ticket")
    async def auth_ws_ticket(body: WsTicketRequest, request: Request) -> WsTicket:
        a = _auth(request)
        s = getattr(request.state, "session", None)
        found = await a.session_user(s.id) if s is not None else None
        if found is None:
            raise HTTPException(401, "sign in first")
        try:
            return a.ws_ticket(found[1], body.console)
        except AuthError as e:
            raise HTTPException(e.status, str(e)) from None

    @app.get("/auth/sso/login")
    async def auth_sso_login(request: Request) -> RedirectResponse:
        ui = be(request).cfg.auth.ui_url.rstrip("/")
        try:
            return RedirectResponse(await _auth(request).sso_start(), status_code=302)
        except Exception as e:  # noqa: BLE001 - not configured / IdP down: back to the sign-in page, with why
            log.warning("SSO start failed", extra={"error": str(e)[:200]})
            return RedirectResponse(f"{ui}/#/signin?error=sso_unavailable", status_code=302)

    @app.get("/auth/sso/callback")
    async def auth_sso_callback(request: Request, code: str = "", state: str = "") -> RedirectResponse:
        ui = be(request).cfg.auth.ui_url.rstrip("/")
        try:
            s, _u = await _auth(request).sso_finish(code, state)
        except AuthError as e:
            log.warning("SSO sign-in failed", extra={"status": e.status})
            return RedirectResponse(f"{ui}/#/signin?error=sso_refused", status_code=302)
        resp = RedirectResponse(f"{ui}/#/", status_code=302)
        _set_session(resp, request, s)
        return resp

    # ------------------------------------------------------------------ user management (admin)
    @app.get("/admin/users")
    async def admin_users(request: Request) -> list[UserProfile]:
        return await _auth(request).list_users()

    @app.post("/admin/users", status_code=201)
    async def admin_create_user(body: UserCreate, request: Request) -> UserProfile:
        try:
            return await _auth(request).create_user(body, principal(request))
        except AuthError as e:
            raise HTTPException(e.status, str(e)) from None

    @app.patch("/admin/users/{user_id}")
    async def admin_update_user(user_id: str, body: UserUpdate, request: Request) -> UserProfile:
        try:
            return await _auth(request).update_user(user_id, body, principal(request))
        except AuthError as e:
            raise HTTPException(e.status, str(e)) from None

    @app.delete("/admin/users/{user_id}", status_code=204)
    async def admin_delete_user(user_id: str, request: Request) -> None:
        try:
            await _auth(request).delete_user(user_id, principal(request))
        except AuthError as e:
            raise HTTPException(e.status, str(e)) from None

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    async def _ingest(backend: BackendApp, events: list[LogEvent]) -> IngestResult:
        out = IngestResult(incidents=[])
        for e in events:
            for o in await backend.ingest(e):
                (out.merged if o.merged else out.incidents).append(o.incident_id)
        log.debug("ingested", extra={"events": len(events), "opened": len(out.incidents), "merged": len(out.merged)})
        return out

    @app.post("/ingest")
    async def ingest(event: LogEvent, request: Request) -> IngestResult:
        return await _ingest(be(request), [event])

    @app.post("/ingest/batch")
    async def ingest_batch(events: list[LogEvent], request: Request) -> IngestResult:
        if len(events) > 1000:
            raise HTTPException(413, "at most 1000 events per batch")
        return await _ingest(be(request), events)

    @app.get("/incidents")
    async def incidents(request: Request, limit: int = 50) -> list[IncidentState]:
        return await be(request).store.list_recent(min(max(limit, 1), 200))

    @app.get("/incidents/{incident_id}")
    @app.get("/incidents/{incident_id}/state")
    async def incident_state(incident_id: str, request: Request, since: int | None = None):
        st = await be(request).store.get(incident_id)
        if st is None:
            raise HTTPException(404, "incident not found")
        if since is not None and st.version <= since:
            return Response(status_code=204)
        return st

    @app.post("/sre/alerts/{incident_id}/ack")
    async def ack_alert(incident_id: str, request: Request) -> AlertSection:
        try:
            return await be(request).alerts.acknowledge(incident_id, who(request))
        except KeyError:
            raise HTTPException(404, "no alert for this incident") from None

    @app.get("/detector/rules")
    async def rules(request: Request) -> RuleSet:
        return be(request).engine.rules

    @app.post("/detector/rules/proposals", status_code=201)
    async def propose_rule(body: RuleRequest, request: Request) -> RuleChangeProposal:
        try:
            return await be(request).rule_editor.propose(body.text, who(request))
        except RuleEditorUnavailable as e:
            raise HTTPException(503, str(e)) from None
        except Exception:  # noqa: BLE001 - model or validation failure: nothing was proposed
            log.warning("rule editor failed", exc_info=True)
            raise HTTPException(502, "could not draft a rule change from that request") from None

    @app.get("/detector/rules/proposals")
    async def proposals(request: Request) -> list[RuleChangeProposal]:
        return list(be(request).rule_editor.proposals.values())

    def service_token(request: Request, authorization: str = Header(default="")) -> None:
        tok = be(request).cfg.meet_bot_token
        if tok and not secrets.compare_digest(authorization, f"Bearer {tok.get_secret_value()}"):
            log.warning("service call refused: bad or missing token", extra={"path": request.url.path})
            raise HTTPException(401, "unauthorised")

    @app.post("/troubleshoot")
    async def troubleshoot(body: TroubleshootRequest, request: Request) -> TroubleshootAdvice:
        return await be(request).troubleshooting.advise(body.text, body.channel)

    @app.post("/changes", status_code=201, dependencies=[Depends(service_token)])
    async def record_change(body: Change, request: Request) -> Change:
        c = be(request).correlator
        if c is None:
            raise HTTPException(503, "the correlator is not enabled")
        try:
            await c.record_change(body)
        except Exception:  # noqa: BLE001
            log.warning("change not recorded", exc_info=True)
            raise HTTPException(502, "the change could not be recorded") from None
        return body

    @app.get("/topology")
    async def topology(request: Request) -> dict:
        c = be(request).correlator
        if c is None:
            raise HTTPException(503, "the correlator is not enabled")
        topo = c.topology
        kinds: dict[str, int] = {}
        for n in topo.nodes.values():
            kinds[n.label] = kinds.get(n.label, 0) + 1
        channels = sorted({ch for ch, _ in topo.paths})
        return {"version": topo.version, "nodes": kinds, "channels": channels,
                "paths": {f"{ch}/{s}": topo.chain(ch, s) for ch, s in sorted(topo.paths)}}  # fmt: skip

    def retriever(request: Request):
        r = be(request).retriever
        if r is None:
            raise HTTPException(503, "knowledge retrieval is not configured")
        return r

    @app.post("/knowledge/search/incidents", dependencies=[Depends(service_token)])
    async def search_incidents(body: IncidentSearchRequest, request: Request) -> IncidentSearchResult:
        try:
            return await retriever(request).search_incidents(body)
        except TimeoutError:
            raise HTTPException(504, "the knowledge search timed out") from None
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001 - Neo4j / embedding failure: the caller says it could not search
            log.warning("incident search failed", exc_info=True)
            raise HTTPException(502, "the knowledge search failed") from None

    @app.post("/knowledge/search/documents", dependencies=[Depends(service_token)])
    async def search_documents(body: DocumentSearchRequest, request: Request) -> DocumentSearchResult:
        try:
            return await retriever(request).search_documents(body)
        except TimeoutError:
            raise HTTPException(504, "the knowledge search timed out") from None
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001
            log.warning("document search failed", exc_info=True)
            raise HTTPException(502, "the knowledge search failed") from None

    @app.post("/meetings/roster", status_code=204, dependencies=[Depends(service_token)])
    async def meeting_roster(body: BridgeRoster, request: Request) -> None:
        """Who is on the bridge now (voice agent): the consoles' live bridges refetch."""
        backend = be(request)
        prior = (await backend.rosters.all()).get(body.incident_id)
        await backend.rosters.put(body)
        backend.bus.publish(ConsoleEvent(type="bridge", incident_id=body.incident_id, ts=body.ts))
        joined = not body.ended and (prior is None or prior.session_id != body.session_id or prior.ended)
        if joined:  # the feed says when MIVA is on the bridge, and when it leaves (not every heartbeat)
            await backend.activity.note(
                body.incident_id, "voice_agent", "meeting started: MIVA joined the bridge, listening", outcome="info"
            )
        elif body.ended and prior is not None and not prior.ended:
            await backend.activity.note(body.incident_id, "voice_agent", "MIVA left the bridge", outcome="info")
        log.info("bridge roster", extra={"incident_id": body.incident_id, "participants": len(body.participants),
                                          "ended": body.ended, "miva_state": body.miva_state})  # fmt: skip

    @app.post("/calls/events", status_code=204, dependencies=[Depends(service_token)])
    async def call_event(body: PhoneCallEvent, request: Request) -> None:
        """The caller agent's progress on an on-call phone call: the incident timeline and MIVA's activity."""
        backend = be(request)
        iid = body.call.incident_id
        try:
            await backend.store.add_timeline(iid, "caller_agent", body.message)
        except UnknownIncident:
            log.warning("call event for an unknown incident", extra={"incident_id": iid})
            return
        outcome = {"reached": "ok", "acknowledged": "ok", "unreached": "failed", "failed": "failed"}
        await backend.activity.note(iid, "caller_agent", body.message, outcome=outcome.get(body.call.state, "running"))
        log.info("call event", extra={"incident_id": iid, "call_id": body.call.call_id, "state": body.call.state})

    @app.post("/meetings/transcript", status_code=202, dependencies=[Depends(service_token)])
    async def meeting_transcript(body: MeetingTranscript, request: Request) -> dict:
        log.info(
            "meeting transcript received",
            extra={"incident_id": body.incident_id, "session_id": body.session_id, "utterances": len(body.utterances)},
        )
        try:
            started = await be(request).controller.on_meeting_ended(body)
        except UnknownIncident:
            log.warning("meeting transcript for an unknown incident", extra={"incident_id": body.incident_id})
            raise HTTPException(404, "incident not found") from None
        return {"summarizing": started}

    @app.get("/sre/overview")
    async def sre_overview(request: Request, range: TimeRange = "24h") -> SreSnapshot:  # noqa: A002
        return await be(request).sre_overview.snapshot(range)

    @app.get("/sre/summaries")
    async def summaries(request: Request) -> list[SummaryForReview]:
        """Meeting summaries waiting for review, except those of incidents in a close review (reviewed there)."""
        in_review = await be(request).close_desk.active()
        return [s for s in await be(request).summarizer.pending() if s.incident_id not in in_review]

    @app.get("/sre/close-reviews")
    async def close_reviews(request: Request) -> list[CloseReviewItem]:
        return await be(request).close_desk.items()

    @app.post("/sre/close-reviews/{incident_id}")
    async def decide_close(incident_id: str, body: CloseDecision, request: Request) -> CloseOutcome:
        try:
            return await be(request).close_desk.decide(incident_id, body, who(request))
        except UnknownIncident:
            raise HTTPException(404, "incident not found") from None
        except (CloseRefused, SummaryNotPending) as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/incidents/{incident_id}/close-via-miva", dependencies=[Depends(service_token)])
    async def close_via_miva(incident_id: str, body: MivaCloseRequest, request: Request) -> CloseOutcome:
        """MCP `close_incident` (SRE console agent; the person approved it on the console)."""
        try:
            return await be(request).close_desk.close_by_miva(incident_id, body)
        except UnknownIncident:
            raise HTTPException(404, "incident not found") from None
        except (CloseRefused, SummaryNotPending) as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/incidents/actions", dependencies=[Depends(service_token)])
    async def record_action(body: ActionRecord, request: Request) -> ActionRecorded:
        """MCP server, after an action a person approved for MIVA on the SRE console or a bridge: on its incident."""
        return await be(request).action_log.record(body)

    @app.post("/incidents/{incident_id}/close-review", dependencies=[Depends(service_token)])
    async def request_close_review(
        incident_id: str, body: CloseReviewRequest, request: Request
    ) -> CloseReviewRequestOutcome:
        """MCP `request_close` (MIVA on the bridge): opens the close review on the SRE console; closes nothing."""
        return await be(request).close_desk.request(incident_id, body)

    @app.post("/incidents/{incident_id}/execution/resume", dependencies=[Depends(service_token)])
    async def resume_plan(incident_id: str, body: ResumePlanRequest, request: Request) -> ResumePlanOutcome:
        """MCP `resume_plan`: a person asked MIVA to ask again. The checks are in the controller (code); the action
        itself still waits for a person's Approve on the SRE console (a new approval)."""
        b = be(request)
        outcome, detail = await b.controller.resume_plan(
            incident_id, requested_by=body.requested_by, max_resumes=b.cfg.agents.max_resumes
        )
        log.info("resume plan", extra={"incident_id": incident_id, "outcome": outcome, "by": body.requested_by})
        return ResumePlanOutcome(incident_id=incident_id, outcome=outcome, detail=detail)  # type: ignore[arg-type]

    @app.post("/incidents/{incident_id}/execution/restart", dependencies=[Depends(service_token)])
    async def request_restart(incident_id: str, body: RestartRequest, request: Request) -> RestartOutcome:
        """MCP `request_restart`: a person on the bridge asked MIVA to restart a system. It becomes the incident's next
        plan revision; the restart waits for a person's Approve on the SRE console (checked in the MCP server)."""
        outcome, detail = await be(request).controller.request_restart(
            incident_id, body.system, requested_by=body.requested_by
        )
        log.info("restart requested", extra={"incident_id": incident_id, "outcome": outcome, "by": body.requested_by})
        return RestartOutcome(incident_id=incident_id, outcome=outcome, detail=detail)  # type: ignore[arg-type]

    @app.get("/sre/triage")
    async def triage_notices(request: Request, limit: int = Query(50, ge=1, le=200)) -> list[TriageNotice]:
        return await be(request).notices.store.recent(limit)

    async def remember(request: Request, n: TriageNotice, via: str) -> None:
        """The decision goes into the person's own history (GET /me/history), keyed by the session's user."""
        p = principal(request)
        what = {"revert": "Reverted"}.get(via, f"{n.decision}")
        await be(request).user_history.record(
            p.user_id, kind="triage_revert" if via == "revert" else "triage_decision", action=n.decision, via=via,
            notice_id=n.id, incident_id=n.incident_id or (n.match.incident_id if n.match else None),
            summary=f"{what} · {n.kind} notice {n.id}{' on ' + n.channel if n.channel else ''}: {n.outcome or ''}"
            f" · {n.summary[:160]}",
            revertible=via != "revert" and revertible(n),
        )  # fmt: skip

    @app.post("/sre/triage/dismiss-all")
    async def triage_dismiss_all(request: Request) -> DismissAllResult:
        decided, skipped = await be(request).triage.dismiss_all(who(request))
        for n in decided:
            await remember(request, n, "dismiss_all")
        return DismissAllResult(decided=decided, skipped=skipped)

    @app.post("/sre/triage/{notice_id}/revert")
    async def triage_revert(notice_id: str, request: Request) -> TriageNotice:
        try:
            n = await be(request).triage.revert(notice_id, who(request))
        except TriageError as e:
            raise HTTPException(409, str(e)) from None
        await be(request).user_history.mark_reverted(principal(request).user_id, notice_id)
        await remember(request, n, "revert")
        return n

    @app.post("/sre/triage/{notice_id}")
    async def triage_decide(notice_id: str, body: TriageDecision, request: Request) -> TriageNotice:
        try:
            n = await be(request).triage.decide(notice_id, body.action, who(request))
        except TriageError as e:
            raise HTTPException(409, str(e)) from None
        await remember(request, n, "button")
        return n

    @app.get("/me/history")
    async def my_history(request: Request, limit: int = Query(50, ge=1, le=200)) -> list[UserActivity]:
        return await be(request).user_history.recent(principal(request).user_id, limit)

    @app.post("/context/pack", dependencies=[Depends(service_token)])
    async def context_pack(body: ContextRequest, request: Request) -> ContextPack:
        return await be(request).context_engine.pack(body)

    @app.post("/sre/summaries/{incident_id}")
    async def approve_summary(incident_id: str, body: SummaryDecision, request: Request) -> SummarySection:
        try:
            return await be(request).controller.approve_summary(incident_id, body.summary, who(request))
        except SummaryNotPending as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/incidents/{incident_id}/close")
    async def close_incident(
        incident_id: str, request: Request, body: CloseIncidentRequest | None = None
    ) -> IncidentState:
        try:
            return await be(request).controller.close(incident_id, who(request), body.resolution_note if body else None)
        except UnknownIncident:
            raise HTTPException(404, "incident not found") from None
        except CloseRefused as e:
            raise HTTPException(409, str(e)) from None

    # ------------------------------------------------------------------ operator desk
    @app.get("/operator/voice-context", dependencies=[Depends(service_token)])
    async def voice_context(
        request: Request,
        channel: Annotated[list[str], Query(max_length=16)] = [],  # noqa: B006 - FastAPI copies it
    ) -> OperatorVoiceContext:
        return await be(request).operator_context.voice_context([c for c in channel if c][:16])

    @app.post("/operator/reports", dependencies=[Depends(service_token)])
    async def operator_report(body: OperatorReport, request: Request) -> ReportOutcome:
        log.info("operator report received", extra={"channel": body.channel, "alarms": len(body.alarms)})
        try:
            return await be(request).operator_desk.submit(body)
        except Exception:  # noqa: BLE001 - the operator must hear that no ticket exists, not a stack trace
            log.exception("operator report failed")
            raise HTTPException(502, "the report could not be turned into a ticket; nothing was raised") from None

    @app.post("/operator/oncall", dependencies=[Depends(service_token)])
    async def oncall(body: OnCallPageRequest, request: Request) -> OnCallPageResult:
        return await be(request).oncall.page(body)

    @app.post("/operator/bridge", dependencies=[Depends(service_token)])
    async def operator_bridge(body: BridgeRequest, request: Request) -> BridgeResult:
        return await be(request).operator_desk.open_bridge(body)

    @app.get("/channels/{channel}/logs", dependencies=[Depends(service_token)])
    async def channel_logs(
        request: Request,
        channel: Annotated[str, Path(pattern=CHANNEL_PATTERN)],
        minutes: Annotated[float, Query(gt=0, le=60)] = 10,
        limit: Annotated[int, Query(ge=1, le=200)] = 40,
    ) -> ChannelLogs:
        return be(request).operator_context.channel_logs(channel, minutes, limit)

    # ------------------------------------------------------------------ operator wall (the multiviewer + MIVA)
    @app.get("/operator/overview")
    async def operator_overview(request: Request, layout: str | None = None) -> OperatorSnapshot:
        return await be(request).wall.snapshot(layout)

    @app.get("/operator/sources")
    async def operator_sources(request: Request) -> list[SourceState]:
        return await be(request).wall.sources()

    @app.get("/operator/sources/{source_id}")
    async def operator_source(request: Request, source_id: Annotated[str, Path(max_length=64)]) -> SourceDetail:
        detail = await be(request).wall.detail(source_id)
        if detail is None:
            raise HTTPException(404, "unknown source")
        return detail

    @app.websocket("/operator/sources/stream")
    async def operator_sources_stream(ws: WebSocket) -> None:
        await ws.accept()
        backend: BackendApp = ws.app.state.backend
        q = backend.multiviewer.subscribe()
        log.info("wall socket opened", extra={"client": ws.client.host if ws.client else None})
        try:
            while True:
                frame = SourceStreamFrame(type="sources", sources=await backend.wall.annotate(await q.get()))
                await ws.send_text(frame.model_dump_json())
        except (WebSocketDisconnect, RuntimeError):
            log.info("wall socket closed")
        finally:
            backend.multiviewer.unsubscribe(q)

    async def remember_approval(request: Request, res: ActionResult, approved: bool) -> None:
        p = principal(request)
        if p.user_id in ("service", UNVERIFIED):
            return
        verb = "Approved" if approved else "Rejected"
        await be(request).user_history.record(
            p.user_id, kind="approval", action="approved" if approved else "rejected", tool=res.tool,
            summary=f"{verb} {res.tool}" + (f" ({'ran' if res.ok else 'failed: ' + (res.error or '')[:120]})"
                                            if approved else ""),
        )  # fmt: skip

    @app.post("/sre/approvals/{token}", dependencies=[Depends(service_token)])
    async def sre_approval(token: str, body: ApprovalDecision, request: Request) -> ActionResult:
        log.info("approval decision received", extra={"approved": body.approved, "by": who(request)})
        res = await be(request).approval_relay.decide(token, body.approved, speaker(request))
        await remember_approval(request, res, body.approved)
        return res

    # ------------------------------------------------------------------ console chat conversations
    def _missing() -> HTTPException:
        return HTTPException(404, "conversation not found")

    @app.post("/conversations", status_code=201, dependencies=[Depends(service_token)])
    async def new_conversation(body: NewConversation, request: Request) -> ConversationInfo:
        return await be(request).conversations.create(body.console, body.seat, body.title)

    @app.post("/conversations/{conversation_id}/turns", dependencies=[Depends(service_token)])
    async def add_turns(conversation_id: ConvId, body: ConversationTurns, request: Request) -> ConversationInfo:
        try:
            return await be(request).conversations.append(conversation_id, body.turns)
        except UnknownConversation:
            raise _missing() from None

    @app.get("/conversations/{conversation_id}/context", dependencies=[Depends(service_token)])
    async def conversation_context(conversation_id: ConvId, request: Request) -> ConversationContext:
        try:
            return await be(request).conversations.context(conversation_id)
        except UnknownConversation:
            raise _missing() from None

    @app.get("/conversations")
    async def list_conversations(
        request: Request, console: ConsoleKind, limit: Annotated[int, Query(ge=1, le=200)] = 50
    ) -> list[ConversationInfo]:
        return await be(request).conversations.list(console, limit)

    @app.get("/conversations/{conversation_id}")
    async def conversation_detail(conversation_id: ConvId, request: Request) -> ConversationDetail:
        try:
            return await be(request).conversations.detail(conversation_id)
        except UnknownConversation:
            raise _missing() from None

    @app.patch("/conversations/{conversation_id}")
    async def rename_conversation(
        conversation_id: ConvId, body: RenameConversation, request: Request
    ) -> ConversationInfo:
        try:
            return await be(request).conversations.rename(conversation_id, body.title)
        except UnknownConversation:
            raise _missing() from None

    @app.delete("/conversations/{conversation_id}", status_code=204)
    async def delete_conversation(conversation_id: ConvId, request: Request) -> Response:
        if not await be(request).conversations.delete(conversation_id):
            raise _missing()
        return Response(status_code=204)

    @app.post("/conversations/{conversation_id}/close")
    async def close_conversation(conversation_id: ConvId, request: Request) -> ConversationInfo:
        try:
            return await be(request).conversations.close(conversation_id)
        except UnknownConversation:
            raise _missing() from None

    # ------------------------------------------------------------------ remediation, handoff, live view
    @app.post("/sre/reports", dependencies=[Depends(service_token)])
    async def sre_report(body: IncidentReport, request: Request) -> IncidentReportOutcome:
        log.info("SRE report received", extra={"channel": body.channel})
        return await be(request).operator_desk.report_incident(body)

    @app.post("/handoff", dependencies=[Depends(service_token)])
    async def handoff(body: HandoffRequest, request: Request) -> HandoffResult:
        log.info("handoff received", extra={"channel": body.channel, "incident": body.incident_id})
        return await be(request).handoff.handle(body)

    @app.get("/incidents/{incident_id}/brief", dependencies=[Depends(service_token)])
    async def brief(incident_id: str, request: Request) -> IncidentLiveBrief:
        st = await be(request).store.get(incident_id)
        if st is None:
            raise HTTPException(404, "unknown incident")
        b = incident_brief(st, invited=be(request).policy.describe(st.bridge.invitees) if st.bridge else [])
        log.info(
            "incident brief served",
            extra={"incident_id": incident_id, "execution": b.execution, "waiting": len(b.waiting_for_approval)},
        )
        return b

    @app.get("/activity")
    async def activity(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=300)] = 60,
        incident_id: Annotated[str | None, Query(max_length=40)] = None,
    ) -> list[ActivityItem]:
        return await be(request).activity.log.recent(limit, incident_id)

    @app.post("/sre/executor/approvals/{token}")
    async def executor_approval(token: str, body: ApprovalDecision, request: Request) -> ActionResult:
        backend = be(request)
        if not backend.waiters.known(token):  # the browser may only decide what the executor is waiting on
            raise HTTPException(404, "no executor action is waiting on that approval")
        log.info("executor approval decision received", extra={"approved": body.approved, "by": who(request)})
        res = await backend.approval_relay.decide(token, body.approved, speaker(request))
        await remember_approval(request, res, body.approved)
        return res

    @app.websocket("/activity/stream")
    async def activity_stream(ws: WebSocket) -> None:
        await ws.accept()
        backend: BackendApp = ws.app.state.backend
        log.info("activity socket opened", extra={"client": ws.client.host if ws.client else None})
        follow = backend.activity.log.follow()
        try:
            for item in reversed(await backend.activity.log.recent(backend.cfg.activity.backlog)):
                await ws.send_text(item.model_dump_json())
            async for item in follow:
                await ws.send_text(item.model_dump_json())
        except WebSocketDisconnect:
            log.info("activity socket closed")
        finally:
            await follow.aclose()

    @app.get("/phone/events")
    async def phone_events(request: Request, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> PhoneEventFeed:
        store = be(request).phone_events
        return PhoneEventFeed(items=await store.recent(limit), stats=await store.stats())

    @app.websocket("/phone/events/stream")
    async def phone_events_stream(ws: WebSocket) -> None:
        await ws.accept()
        backend: BackendApp = ws.app.state.backend
        store = backend.phone_events
        log.info("phone events socket opened", extra={"client": ws.client.host if ws.client else None})
        follow = store.follow()
        try:
            stats = await store.stats()
            for item in reversed(await store.recent(backend.cfg.phone_listener.backlog)):
                await ws.send_text(PhoneEventFrame(type="event", item=item, stats=stats).model_dump_json())
            if stats is not None:
                await ws.send_text(PhoneEventFrame(type="stats", stats=stats).model_dump_json())
            async for frame in follow:
                await ws.send_text(frame.model_dump_json())
        except WebSocketDisconnect:
            log.info("phone events socket closed")
        finally:
            await follow.aclose()

    @app.post("/phone/calls/frames")
    async def phone_call_frames(frames: list[PhoneCallFrame], request: Request) -> dict:
        await be(request).phone_calls.put(frames)
        return {"stored": len(frames)}

    @app.get("/phone/calls")
    async def phone_calls(request: Request, limit: Annotated[int, Query(ge=1, le=50)] = 10) -> PhoneCallFeed:
        return await be(request).phone_calls.feed(limit)

    @app.post("/phone/calls/{session_id}/owner-reply")
    async def phone_owner_reply(session_id: str, body: PhoneOwnerDecision, request: Request) -> CallDeskResult:
        who = principal(request)
        res = await be(request).owner_replies.send(session_id, OwnerReply(decision=body.decision, by=who.username))
        log.info("owner replied on a call", extra={"session_id": session_id, "decision": body.decision,
                                                   "ok": res.ok, "by": who.username})  # fmt: skip
        return res

    @app.get("/phone/controls")
    async def phone_controls(request: Request) -> PhoneControls:
        return await be(request).phone_controls.state(principal(request).username)

    @app.post("/phone/controls/bluetooth")
    async def phone_bluetooth(body: PhoneBluetoothAction, request: Request) -> PhoneControls:
        return await be(request).phone_controls.bluetooth(body.action, principal(request).username)

    @app.post("/phone/controls/auto-answer")
    async def phone_auto_answer(body: PhoneAutoAnswerChange, request: Request) -> PhoneControls:
        return await be(request).phone_controls.set_auto_answer(body.enabled, principal(request).username)

    @app.websocket("/phone/calls/stream")
    async def phone_calls_stream(ws: WebSocket) -> None:
        await ws.accept()
        backend: BackendApp = ws.app.state.backend
        store = backend.phone_calls
        follow = store.follow()
        try:
            feed = await store.feed(5)
            for call in reversed(feed.calls):
                await ws.send_text(PhoneCallFrame(type="call", call=call).model_dump_json())
            for line in feed.lines:
                await ws.send_text(PhoneCallFrame(type="line", line=line).model_dump_json())
            async for frame in follow:
                await ws.send_text(frame.model_dump_json())
        except WebSocketDisconnect:
            log.info("phone calls socket closed")
        finally:
            await follow.aclose()

    @app.websocket("/events")
    async def events(ws: WebSocket) -> None:
        await ws.accept()
        backend: BackendApp = ws.app.state.backend
        log.info("events socket opened", extra={"client": ws.client.host if ws.client else None})
        try:
            async for frame in backend.bus.subscribe():
                await ws.send_text(frame.model_dump_json())
        except WebSocketDisconnect:
            log.info("events socket closed")
            return

    return app


app = create_app()
