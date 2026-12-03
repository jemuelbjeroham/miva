"""The auth service: who is signed in, and the user management behind the admin's config page.

- Local sign-in: username + password (scrypt). Five wrong passwords in a row lock the account for five minutes. An
  unknown username costs the same time as a wrong password (no account enumeration). The answer never says which
  of the two was wrong.
- First start with no users: the bootstrap admin (admin / admin by default) is created and flagged: the console asks
  to change the password, and the backend logs a warning on every start until it is changed.
- Sessions: 8 h, server-side, with a CSRF token. Changing a user's role, password or disabling them signs them out.
- Guards (code): nobody deletes, disables or demotes themselves; the last enabled admin can't be removed or
  demoted; usernames are unique.
- SSO: the provider (sso.py) proves who it is; this service provisions / updates the user and starts the session.
- The voice agent: a one-minute signed ticket opens a console socket as the signed-in user (only for a console the
  user may act on), and the voice agent's act-as assertions on that user's behalf are verified here.
Every sign-in, sign-out and change is an audit log line (audit.py) with who did it; never a password.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from miva_auth.policy import AccessPolicy
from miva_auth.tokens import TokenError, sign, verify
from miva_config.config import AuthSettings
from miva_contracts.auth import (
    AuthConfig,
    Principal,
    SessionInfo,
    UserCreate,
    UserProfile,
    UserUpdate,
    WsTicket,
)
from miva_observability import get_logger

from .audit import audit
from .passwords import DUMMY_HASH, hash_password, verify_password
from .sessions import Session, SessionStore
from .sso import DisabledSso, SsoError, SsoIdentity, SsoProvider
from .users import UserRecord, UserStore

log = get_logger(__name__)


class AuthError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def principal_of(u: UserRecord) -> Principal:
    return Principal(user_id=u.id, username=u.username, display_name=u.display_name, role=u.role,  # type: ignore[arg-type]
                     provider=u.provider)  # type: ignore[arg-type]  # fmt: skip


class AuthService:
    def __init__(
        self,
        users: UserStore,
        sessions: SessionStore,
        policy: AccessPolicy,
        cfg: AuthSettings,
        *,
        key: bytes,
        sso: SsoProvider | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.users, self.sessions, self.policy, self.cfg, self.key = users, sessions, policy, cfg, key
        self.sso = sso or DisabledSso()
        self.clock = clock
        self._failures: dict[str, tuple[int, datetime]] = {}
        self._seen_tickets: dict[str, float] = {}

    def config(self) -> AuthConfig:
        return AuthConfig(local_enabled=self.cfg.local_enabled, sso_enabled=self.sso.enabled,
                          sso_label=self.cfg.sso_label)  # fmt: skip

    # ------------------------------------------------------------------ start
    async def bootstrap(self) -> None:
        users = await self.users.list()
        if not users and self.cfg.bootstrap_admin:
            u = UserRecord(username=self.cfg.bootstrap_username.lower(), display_name="Administrator", role="admin",
                           password_hash=hash_password(self.cfg.bootstrap_password), default_password=True)  # fmt: skip
            await self.users.save(u)
            audit("user.bootstrap", None, target=u.username, role="admin")
            users = [u]
        if any(u.default_password and not u.disabled for u in users):
            log.warning("a user still has the bootstrap password: change it on the console (Config > Users)")
        log.info("auth ready", extra={"users": len(users), "store": self.users.name, "sso": self.sso.enabled})

    # ------------------------------------------------------------------ sessions
    async def _start(self, u: UserRecord) -> Session:
        now = self.clock()
        s = Session.new(u.id, now, now + timedelta(seconds=self.cfg.session_ttl_s))
        await self.sessions.put(s)
        u.last_login_at, u.updated_at = now, u.updated_at
        await self.users.save(u)
        return s

    async def login(self, username: str, password: str) -> tuple[Session, UserRecord]:
        if not self.cfg.local_enabled:
            raise AuthError(403, "local sign-in is turned off: use SSO")
        name, now = username.strip().lower(), self.clock()
        fails, since = self._failures.get(name, (0, now))
        if fails >= self.cfg.login_max_failures and now - since < timedelta(seconds=self.cfg.lockout_s):
            audit("login.locked", None, target=name)
            raise AuthError(429, "too many failed sign-ins: try again in a few minutes")
        u = await self.users.by_username(name)
        ok = verify_password(password, u.password_hash if u and u.provider == "local" else DUMMY_HASH)
        if not ok or u is None or u.disabled or u.provider != "local":
            n = fails + 1 if now - since < timedelta(seconds=self.cfg.lockout_s) else 1
            self._failures[name] = (n, since if n > 1 else now)
            audit("login.failed", None, target=name, failures=n, disabled=bool(u and u.disabled))
            raise AuthError(401, "wrong username or password")
        self._failures.pop(name, None)
        s = await self._start(u)
        audit("login", principal_of(u), provider="local")
        return s, u

    async def session_user(self, session_id: str | None) -> tuple[Session, UserRecord] | None:
        if not session_id:
            return None
        s = await self.sessions.get(session_id)
        if s is None or s.expires_at <= self.clock():
            return None
        u = await self.users.get(s.user_id)
        if u is None or u.disabled:
            await self.sessions.delete(session_id)
            return None
        return s, u

    async def logout(self, session_id: str | None, who: Principal | None) -> None:
        if session_id:
            await self.sessions.delete(session_id)
        audit("logout", who)

    def info(self, s: Session, u: UserRecord) -> SessionInfo:
        return SessionInfo(
            user=u.profile(), consoles=self.policy.consoles(u.role), permissions=self.policy.permissions(u.role),  # type: ignore[arg-type]
            csrf_token=s.csrf, expires_at=s.expires_at, default_password=u.default_password,
        )  # fmt: skip

    async def change_password(self, u: UserRecord, current: str, new: str) -> None:
        if u.provider != "local":
            raise AuthError(400, "SSO accounts change their password at the identity provider")
        if not verify_password(current, u.password_hash):
            audit("password.change_failed", principal_of(u))
            raise AuthError(403, "the current password is wrong")
        u.password_hash, u.default_password, u.updated_at = hash_password(new), False, self.clock()
        await self.users.save(u)
        audit("password.changed", principal_of(u), target=u.username)

    # ------------------------------------------------------------------ user management (admin)
    async def list_users(self) -> list[UserProfile]:
        return [u.profile() for u in await self.users.list()]

    async def create_user(self, body: UserCreate, by: Principal) -> UserProfile:
        if await self.users.by_username(body.username) is not None:
            raise AuthError(409, f"the username '{body.username}' is taken")
        u = UserRecord(username=body.username.lower(), display_name=body.display_name.strip(), role=body.role,
                       email=body.email, password_hash=hash_password(body.password))  # fmt: skip
        await self.users.save(u)
        audit("user.created", by, target=u.username, role=u.role)
        return u.profile()

    async def _admins_left(self, without: str) -> int:
        return sum(1 for x in await self.users.list() if x.role == "admin" and not x.disabled and x.id != without)

    async def update_user(self, user_id: str, body: UserUpdate, by: Principal) -> UserProfile:
        u = await self.users.get(user_id)
        if u is None:
            raise AuthError(404, "no such user")
        demoting = body.role is not None and body.role != "admin" and u.role == "admin"
        disabling = body.disabled is True and not u.disabled
        if u.id == by.user_id and (demoting or disabling):
            raise AuthError(409, "you can't remove your own admin role or disable yourself")
        if (demoting or disabling) and u.role == "admin" and await self._admins_left(u.id) == 0:
            raise AuthError(409, "this is the last admin: make someone else an admin first")
        changes: dict[str, object] = {}
        if body.display_name is not None:
            u.display_name = changes["display_name"] = body.display_name.strip()
        if body.email is not None:
            u.email = changes["email"] = body.email or None
        if body.role is not None and body.role != u.role:
            u.role = changes["role"] = body.role
        if body.disabled is not None and body.disabled != u.disabled:
            u.disabled = changes["disabled"] = body.disabled
        if body.password is not None:
            if u.provider != "local":
                raise AuthError(400, "SSO accounts have no MIVA password")
            u.password_hash, u.default_password = hash_password(body.password), False
            changes["password"] = "changed"
        u.updated_at = self.clock()
        await self.users.save(u)
        signed_out = 0
        if {"role", "disabled", "password"} & changes.keys() and u.id != by.user_id:
            signed_out = await self.sessions.delete_user(u.id)
        audit("user.updated", by, target=u.username, fields=sorted(changes), signed_out=signed_out)
        return u.profile()

    async def delete_user(self, user_id: str, by: Principal) -> None:
        u = await self.users.get(user_id)
        if u is None:
            raise AuthError(404, "no such user")
        if u.id == by.user_id:
            raise AuthError(409, "you can't delete your own account")
        if u.role == "admin" and await self._admins_left(u.id) == 0:
            raise AuthError(409, "this is the last admin: make someone else an admin first")
        await self.sessions.delete_user(u.id)
        await self.users.delete(u.id)
        audit("user.deleted", by, target=u.username, role=u.role)

    # ------------------------------------------------------------------ SSO
    async def sso_start(self) -> str:
        url, pending = await self.sso.start()
        await self.sessions.put_pending(pending["state"], pending, 600)
        audit("sso.start", None)
        return url

    async def sso_finish(self, code: str, state: str) -> tuple[Session, UserRecord]:
        pending = await self.sessions.pop_pending(state)
        if pending is None:
            raise AuthError(400, "the sign-in expired or was already used: start again")
        try:
            ident: SsoIdentity = await self.sso.finish(code, pending)
        except SsoError as e:
            audit("sso.refused", None, reason=str(e)[:200])
            raise AuthError(403, str(e)) from None
        u = await self.users.by_external("sso", ident.subject)
        if u is None:
            name = ident.username
            if await self.users.by_username(name) is not None:
                name = f"{name}.sso"
            u = UserRecord(username=name, display_name=ident.display_name, role=ident.role, email=ident.email,
                           provider="sso", external_id=ident.subject)  # fmt: skip
            audit("user.provisioned", None, target=u.username, role=u.role, provider="sso")
        else:  # the IdP is the source of truth for SSO users: role and name follow it at every sign-in
            u.role, u.display_name, u.email = ident.role, ident.display_name, ident.email
        if u.disabled:
            raise AuthError(403, "this account is disabled in MIVA")
        s = await self._start(u)
        audit("login", principal_of(u), provider="sso")
        return s, u

    # ------------------------------------------------------------------ the voice agent
    def ws_ticket(self, u: UserRecord, console: str) -> WsTicket:
        if self.policy.console(u.role, console) != "full" or not self.policy.can(u.role, f"voice.{console}"):
            raise AuthError(403, f"your role can't use MIVA on the {console} console")
        p = principal_of(u)
        token = sign({"user": p.model_dump(), "console": console}, self.key, typ="ws", ttl_s=self.cfg.ws_ticket_ttl_s)
        audit("ws.ticket", p, console=console)
        return WsTicket(ticket=token, expires_at=self.clock() + timedelta(seconds=self.cfg.ws_ticket_ttl_s))

    async def act_as(self, assertion: str) -> Principal:
        """The voice agent acts for the user who opened the console socket (signed with the shared key)."""
        try:
            claims = verify(assertion, self.key, typ="act_as")
        except TokenError as e:
            raise AuthError(401, f"bad act-as assertion: {e}") from None
        p = Principal.model_validate(claims["user"])
        u = await self.users.get(p.user_id)
        if u is None or u.disabled:
            raise AuthError(403, "that user can no longer act in MIVA")
        return principal_of(u)  # the current role, not the one in the assertion
