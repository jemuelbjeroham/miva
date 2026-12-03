"""MIVA's users: local accounts (password hash) and SSO users (provisioned at their first sign-in, no password).

`Neo4jUserStore`: (:Person:User {id, username, ...}) in the graph, the same Person that approvals, tickets and
decisions link to; `MemoryUserStore`: tests and runs without a graph. Usernames are unique (lower case).
The password hash never leaves this module and the auth service: `UserRecord.profile()` is what goes on the wire.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4

from miva_contracts.auth import UserProfile
from miva_graph.client import GraphClient
from neo4j import AsyncManagedTransaction


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class UserRecord:
    username: str
    display_name: str
    role: str
    password_hash: str | None = None
    email: str | None = None
    provider: str = "local"
    external_id: str | None = None  # the IdP's stable `sub` for SSO users
    disabled: bool = False
    default_password: bool = False
    id: str = field(default_factory=lambda: f"USR-{uuid4().hex[:10]}")
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)
    last_login_at: datetime | None = None

    def profile(self) -> UserProfile:
        return UserProfile(
            id=self.id, username=self.username, display_name=self.display_name, role=self.role,  # type: ignore[arg-type]
            email=self.email, provider=self.provider, disabled=self.disabled,  # type: ignore[arg-type]
            created_at=self.created_at, updated_at=self.updated_at, last_login_at=self.last_login_at,
        )  # fmt: skip


class UserStore(Protocol):
    name: str

    async def list(self) -> list[UserRecord]: ...
    async def get(self, user_id: str) -> UserRecord | None: ...
    async def by_username(self, username: str) -> UserRecord | None: ...
    async def by_external(self, provider: str, external_id: str) -> UserRecord | None: ...
    async def save(self, u: UserRecord) -> None: ...  # create or replace
    async def delete(self, user_id: str) -> bool: ...


class MemoryUserStore:
    name = "memory"

    def __init__(self) -> None:
        self.users: dict[str, UserRecord] = {}

    async def list(self) -> list[UserRecord]:
        return [replace(u) for u in sorted(self.users.values(), key=lambda u: u.username)]

    async def get(self, user_id: str) -> UserRecord | None:
        u = self.users.get(user_id)
        return replace(u) if u else None

    async def by_username(self, username: str) -> UserRecord | None:
        u = next((x for x in self.users.values() if x.username == username.lower()), None)
        return replace(u) if u else None

    async def by_external(self, provider: str, external_id: str) -> UserRecord | None:
        u = next((x for x in self.users.values() if x.provider == provider and x.external_id == external_id), None)
        return replace(u) if u else None

    async def save(self, u: UserRecord) -> None:
        self.users[u.id] = replace(u)

    async def delete(self, user_id: str) -> bool:
        return self.users.pop(user_id, None) is not None


_FIELDS = (
    "username", "display_name", "role", "password_hash", "email", "provider", "external_id", "disabled",
    "default_password", "created_at", "updated_at", "last_login_at",
)  # fmt: skip


def _native(v):
    return v.to_native() if hasattr(v, "to_native") else v


class Neo4jUserStore:
    name = "neo4j"

    def __init__(self, graph: GraphClient) -> None:
        self.g = graph

    async def _find(self, where: str, params: dict) -> list[UserRecord]:
        proj = ", ".join(f".{f}" for f in _FIELDS)
        rows = await self.g.read(f"MATCH (u:User) WHERE {where} RETURN u.id AS id, u {{{proj}}} AS u", params)
        out = []
        for r in rows:
            props = {k: _native(v) for k, v in r["u"].items() if v is not None}
            out.append(UserRecord(id=r["id"], **props))
        return out

    async def list(self) -> list[UserRecord]:
        return sorted(await self._find("true", {}), key=lambda u: u.username)

    async def get(self, user_id: str) -> UserRecord | None:
        found = await self._find("u.id = $id", {"id": user_id})
        return found[0] if found else None

    async def by_username(self, username: str) -> UserRecord | None:
        found = await self._find("u.username = $u", {"u": username.lower()})
        return found[0] if found else None

    async def by_external(self, provider: str, external_id: str) -> UserRecord | None:
        found = await self._find("u.provider = $p AND u.external_id = $x", {"p": provider, "x": external_id})
        return found[0] if found else None

    async def save(self, u: UserRecord) -> None:
        props = {f: getattr(u, f) for f in _FIELDS}
        props["name"] = u.display_name  # entity resolution full-text index reads `name`

        async def tx(t: AsyncManagedTransaction) -> None:
            await t.run("MERGE (u:Person:User {id: $id}) SET u += $props", id=u.id, props=props)
            nulls = [f for f, v in props.items() if v is None]
            if nulls:
                await t.run("MATCH (u:User {id: $id}) " + " ".join(f"REMOVE u.{f}" for f in nulls), id=u.id)

        await self.g.write(tx)

    async def delete(self, user_id: str) -> bool:
        """The account goes; the Person stays (approvals and tickets keep pointing at who did them)."""

        async def tx(t: AsyncManagedTransaction) -> int:
            res = await t.run(
                "MATCH (u:User {id: $id}) REMOVE u:User SET u.deleted_at = datetime(), u.password_hash = null "
                "RETURN count(u) AS n",
                id=user_id,
            )
            rec = await res.single()
            return int(rec["n"]) if rec else 0

        return bool(await self.g.write(tx))
