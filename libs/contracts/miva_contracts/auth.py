"""Authentication wire models: users, sessions, sign-in (local accounts, SSO provisioned), WebSocket tickets.

Roles (policies/permissions.yaml): admin (everything), sre (SRE console + read-only operator console), operator
(operator console). Who a person is always comes from their session (or, for the voice agent's sockets, from a
ticket the backend signed), never from a request body or a model.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

UserRole = Literal["admin", "sre", "operator"]
AuthProvider = Literal["local", "sso"]
ConsoleName = Literal["operator", "sre", "admin"]
ConsoleAccess = Literal["full", "read", "none"]
USERNAME_PATTERN = r"^[a-z0-9][a-z0-9._-]{1,62}$"


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Principal(_Wire):
    """Who is acting: a signed-in user (or, with auth off in tests, the unverified console seat)."""

    user_id: str
    username: str
    display_name: str
    role: UserRole
    provider: AuthProvider = "local"

    @property
    def seat(self) -> str:
        """How the person is named in tickets, timelines, approvals and audit: "Jane Doe (jdoe)"."""
        return f"{self.display_name} ({self.username})"


class UserProfile(_Wire):
    """A MIVA user (no password: that stays in the backend's user store, hashed)."""

    id: str
    username: str
    display_name: str
    role: UserRole
    email: str | None = None
    provider: AuthProvider = "local"
    disabled: bool = False
    created_at: datetime
    updated_at: datetime
    last_login_at: datetime | None = None


class LoginRequest(_Wire):
    """POST /auth/login"""

    username: Annotated[str, Field(min_length=1, max_length=64)]
    password: Annotated[str, Field(min_length=1, max_length=256)]


class SessionInfo(_Wire):
    """GET /auth/me, POST /auth/login: the signed-in user and what they may open and do."""

    user: UserProfile
    consoles: dict[ConsoleName, ConsoleAccess]
    permissions: list[str]
    csrf_token: str  # send back as X-CSRF-Token on every change (the session cookie itself is httpOnly)
    expires_at: datetime
    default_password: bool = False  # still the bootstrap password: the console asks to change it


class AuthConfig(_Wire):
    """GET /auth/config: what the sign-in page offers."""

    local_enabled: bool
    sso_enabled: bool
    sso_label: str = "Sign in with SSO"


class UserCreate(_Wire):
    """POST /admin/users"""

    username: Annotated[str, Field(pattern=USERNAME_PATTERN)]
    display_name: Annotated[str, Field(min_length=1, max_length=120)]
    role: UserRole
    password: Annotated[str, Field(min_length=8, max_length=256)]
    email: Annotated[str | None, Field(max_length=254)] = None


class UserUpdate(_Wire):
    """PATCH /admin/users/{id}: only the fields given change."""

    display_name: Annotated[str | None, Field(min_length=1, max_length=120)] = None
    role: UserRole | None = None
    password: Annotated[str | None, Field(min_length=8, max_length=256)] = None
    email: Annotated[str | None, Field(max_length=254)] = None
    disabled: bool | None = None


class PasswordChange(_Wire):
    """POST /auth/password: the signed-in user changes their own password."""

    current: Annotated[str, Field(min_length=1, max_length=256)]
    new: Annotated[str, Field(min_length=8, max_length=256)]


class WsTicketRequest(_Wire):
    """POST /auth/ws-ticket: which console the voice / chat socket is for."""

    console: Literal["operator", "sre"]


class WsTicket(_Wire):
    """A one-minute signed ticket to open a voice / chat socket on the voice agent as the signed-in user."""

    ticket: str
    expires_at: datetime


__all__ = [
    "AuthConfig",
    "ConsoleAccess",
    "ConsoleName",
    "LoginRequest",
    "PasswordChange",
    "Principal",
    "SessionInfo",
    "USERNAME_PATTERN",
    "UserCreate",
    "UserProfile",
    "UserRole",
    "UserUpdate",
    "WsTicket",
    "WsTicketRequest",
]
