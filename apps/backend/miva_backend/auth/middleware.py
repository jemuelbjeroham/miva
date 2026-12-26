"""Access control for every request and socket (pure ASGI, so WebSockets are covered too). Deny by default.

Order of checks:
1. auth off (tests only): everyone is the unverified console seat, with full access.
2. public: the sign-in endpoints, CORS preflight, `auth.open_paths` (health, the simulator's log push).
3. a MIVA service (Authorization: Bearer <service token>): allowed everywhere except user management. With an
   X-Miva-Act-As assertion (the voice agent, on behalf of the signed-in user who opened the console socket) the
   request is that user's, and their role's permissions apply.
4. a console session (httpOnly cookie): the route's permission (RULES) must be granted to the user's role
   (policies/permissions.yaml); a route not in RULES needs admin. Changes (POST/PUT/PATCH/DELETE) must carry the
   session's X-CSRF-Token.
The principal lands in `request.state.principal` (and `.session`): handlers take who acted from there, never from a
request body.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from http.cookies import SimpleCookie

from miva_contracts.auth import Principal
from miva_observability import get_logger
from starlette.responses import JSONResponse

from .audit import audit
from .service import AuthError, AuthService, principal_of

log = get_logger(__name__)

UNVERIFIED = Principal(user_id="console:unverified", username="unverified", display_name="console", role="admin")
SERVICE = Principal(user_id="service", username="service", display_name="MIVA service", role="admin")
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}

# (methods, path pattern, permission). First match wins. Anything else needs admin ("*").
RULES: list[tuple[set[str], re.Pattern, str]] = [
    (m, re.compile(p), perm)
    for m, p, perm in [
        ({"GET"}, r"^/incidents(/[^/]+(/state)?)?$", "incidents.view"),
        ({"GET"}, r"^/topology$", "incidents.view"),
        ({"GET"}, r"^/detector/rules(/proposals)?$", "incidents.view"),
        ({"POST"}, r"^/detector/rules/proposals$", "rules.propose"),
        ({"POST"}, r"^/sre/alerts/[^/]+/ack$", "sre.act"),
        ({"POST"}, r"^/troubleshoot$", "sre.act"),
        ({"GET"}, r"^/sre/(summaries|triage|overview|close-reviews)$", "sre.view"),
        ({"POST"}, r"^/sre/close-reviews/[^/]+$", "incidents.close"),
        ({"POST"}, r"^/sre/summaries/[^/]+$", "summaries.approve"),
        ({"POST"}, r"^/sre/triage/[^/]+(/revert)?$", "triage.decide"),
        ({"POST"}, r"^/sre/executor/approvals/[^/]+$", "approvals.decide"),
        ({"POST"}, r"^/sre/approvals/[^/]+$", "approvals.decide"),
        ({"POST"}, r"^/incidents/[^/]+/close$", "incidents.close"),
        ({"GET"}, r"^/activity(/stream)?$", "sre.view"),
        ({"GET"}, r"^/phone/events(/stream)?$", "sre.view"),
        ({"GET"}, r"^/phone/calls(/stream)?$", "sre.view"),
        ({"POST"}, r"^/phone/calls/[^/]+/owner-reply$", "sre.act"),
        ({"GET"}, r"^/phone/controls$", "sre.view"),
        ({"POST"}, r"^/phone/controls/(bluetooth|auto-answer)$", "sre.act"),
        ({"GET"}, r"^/operator/(overview|sources(/[^/]+)?|sources/stream)$", "operator.view"),
        ({"POST"}, r"^/operator/(reports|oncall|bridge)$", "operator.act"),
        ({"POST"}, r"^/sre/reports$", "sre.act"),
        ({"POST"}, r"^/handoff$", "sre.act"),
        ({"GET", "POST", "PATCH", "DELETE"}, r"^/conversations(/.*)?$", "conversations.use"),
        ({"GET"}, r"^/events$", "incidents.view"),
        ({"GET", "POST", "PATCH", "DELETE"}, r"^/admin/.*$", "users.manage"),
    ]
]
SESSION_ONLY = {"/auth/me", "/auth/logout", "/auth/password", "/auth/ws-ticket", "/me/history"}  # any signed-in user
PUBLIC = {"/auth/config", "/auth/login", "/auth/sso/login", "/auth/sso/callback"}


def cookie_value(raw: str, name: str) -> str | None:
    if not raw:
        return None
    c = SimpleCookie()
    try:
        c.load(raw)
    except Exception:  # noqa: BLE001 - a malformed Cookie header is no session
        return None
    m = c.get(name)
    return m.value if m else None


def permission_for(method: str, path: str) -> str:
    for methods, rx, perm in RULES:
        if method in methods and rx.match(path):
            return perm
    return "*"


class AuthMiddleware:
    """`backend()` returns the running BackendApp (None while it starts): config, the auth service and the services'
    token are read from it at request time."""

    def __init__(self, app, *, backend: Callable[[], object | None]) -> None:
        self.app, self.backend = app, backend

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        state = scope.setdefault("state", {})
        be = self.backend()
        cfg = getattr(be, "cfg", None)
        if cfg is not None and not cfg.auth.enabled:
            state["principal"], state["session"] = UNVERIFIED, None
            return await self.app(scope, receive, send)
        path = scope["path"]
        method = "GET" if scope["type"] == "websocket" else scope["method"]
        open_paths = set(cfg.auth.open_paths) if cfg is not None else {"/healthz"}
        if method == "OPTIONS" or path in PUBLIC or path in open_paths:
            state["principal"], state["session"] = None, None
            return await self.app(scope, receive, send)
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        auth: AuthService | None = getattr(be, "auth", None)
        if auth is None or cfg is None:
            return await self._deny(scope, receive, send, 503, "sign-in is not ready")
        token = cfg.meet_bot_token.get_secret_value() if cfg.meet_bot_token else None
        bearer = headers.get("authorization", "")
        if token and bearer == f"Bearer {token}":
            if path.startswith("/admin/"):
                return await self._deny(scope, receive, send, 403, "services can't manage users")
            who = SERVICE
            if headers.get("x-miva-act-as"):
                try:
                    who = await auth.act_as(headers["x-miva-act-as"])
                except AuthError as e:
                    return await self._deny(scope, receive, send, e.status, str(e))
                perm = permission_for(method, path)
                if perm != "*" and not auth.policy.can(who.role, perm):
                    audit("access.denied", who, path=path, permission=perm, via="voice")
                    return await self._deny(scope, receive, send, 403, f"your role can't do that ({perm})")
            state["principal"], state["session"] = who, None
            return await self.app(scope, receive, send)
        sid = cookie_value(headers.get("cookie", ""), cfg.auth.cookie_name)
        found = await auth.session_user(sid)
        if found is None:
            return await self._deny(scope, receive, send, 401, "sign in first")
        session, user = found
        who = principal_of(user)
        if path not in SESSION_ONLY:
            perm = permission_for(method, path)
            if not auth.policy.can(user.role, perm):
                audit("access.denied", who, path=path, permission=perm)
                return await self._deny(scope, receive, send, 403, "your role can't do that")
        if method in UNSAFE and headers.get("x-csrf-token") != session.csrf:
            audit("access.denied", who, path=path, reason="csrf")
            return await self._deny(scope, receive, send, 403, "missing or wrong CSRF token: reload the console")
        state["principal"], state["session"] = who, session
        return await self.app(scope, receive, send)

    async def _deny(self, scope, receive, send, status: int, detail: str) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4401 if status == 401 else 4403, "reason": detail[:120]})
            return
        await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)


Handler = Callable[..., Awaitable[None]]
