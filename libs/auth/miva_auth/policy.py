"""Roles and permissions (policies/permissions.yaml). Deterministic, deny by default: an unknown role has no
permission and no console; a permission not listed for a role is refused. `*` grants everything (admin)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
from miva_contracts.auth import ConsoleAccess, ConsoleName

CONSOLES: tuple[ConsoleName, ...] = ("operator", "sre", "admin")


class PolicyError(ValueError):
    """permissions.yaml is malformed."""


@dataclass(frozen=True)
class RolePolicy:
    permissions: frozenset[str]
    consoles: dict[str, str]
    approver_role: str | None


class AccessPolicy:
    def __init__(self, roles: dict[str, RolePolicy]) -> None:
        self.roles = roles

    @classmethod
    def load(cls, policy_dir: Path) -> AccessPolicy:
        data = yaml.safe_load((Path(policy_dir) / "permissions.yaml").read_text()) or {}
        roles = {}
        for name, spec in (data.get("roles") or {}).items():
            consoles = dict((spec or {}).get("consoles") or {})
            bad = {k: v for k, v in consoles.items() if k not in CONSOLES or v not in ("full", "read", "none")}
            if bad:
                raise PolicyError(f"permissions.yaml {name}: bad consoles {bad}")
            roles[str(name)] = RolePolicy(
                frozenset((spec or {}).get("permissions") or []), consoles, (spec or {}).get("approver_role")
            )
        for needed in ("admin", "sre", "operator"):
            if needed not in roles:
                raise PolicyError(f"permissions.yaml has no role '{needed}'")
        return cls(roles)

    def can(self, role: str, permission: str) -> bool:
        r = self.roles.get(role)
        return r is not None and ("*" in r.permissions or permission in r.permissions)

    def console(self, role: str, console: str) -> ConsoleAccess:
        r = self.roles.get(role)
        if r is None:
            return "none"
        return r.consoles.get(console, "none")  # type: ignore[return-value]

    def consoles(self, role: str) -> dict[str, ConsoleAccess]:
        return {c: self.console(role, c) for c in CONSOLES}

    def permissions(self, role: str) -> list[str]:
        r = self.roles.get(role)
        return sorted(r.permissions) if r else []

    def approver_role(self, role: str) -> str | None:
        r = self.roles.get(role)
        return r.approver_role if r else None
