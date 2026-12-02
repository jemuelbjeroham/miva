"""Knowledge access: which access levels a caller (and a seat role) may retrieve. policies/knowledge_access.yaml.

Deterministic code, deny by default (CLAUDE.md rule 4):
- the caller is set by code from the transport (MIVA's own workflow = "system", a console = its MCP endpoint),
  never by a model; an unknown caller gets no levels;
- a known seat role narrows the caller's levels (intersection); an unknown role gets no levels;
- the levels are applied INSIDE the store query, so a chunk above them never leaves the store.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml
from miva_contracts.knowledge import ACCESS_LEVELS
from miva_observability import get_logger

log = get_logger(__name__)


class KnowledgeAccessError(ValueError):
    """knowledge_access.yaml is malformed or names a level that does not exist."""


@dataclass(frozen=True)
class KnowledgeAccess:
    callers: dict[str, tuple[str, ...]]
    roles: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @classmethod
    def from_dir(cls, policy_dir: Path) -> KnowledgeAccess:
        data = yaml.safe_load((Path(policy_dir) / "knowledge_access.yaml").read_text()) or {}
        declared = tuple(data.get("levels") or ())
        if declared != ACCESS_LEVELS:
            raise KnowledgeAccessError(f"knowledge_access.yaml levels must be {list(ACCESS_LEVELS)}, got {declared}")

        def levels(section: str) -> dict[str, tuple[str, ...]]:
            out = {}
            for name, lv in (data.get(section) or {}).items():
                unknown = sorted(set(lv or []) - set(ACCESS_LEVELS))
                if unknown:
                    raise KnowledgeAccessError(f"knowledge_access.yaml {section}.{name}: unknown levels {unknown}")
                out[str(name)] = tuple(x for x in ACCESS_LEVELS if x in (lv or []))  # keep the canonical order
            return out

        access = cls(levels("callers"), levels("roles"))
        if not access.callers:
            raise KnowledgeAccessError("knowledge_access.yaml lists no callers")
        log.info("knowledge access loaded", extra={"callers": {c: list(v) for c, v in access.callers.items()}})
        return access

    def levels(self, caller: str, role: str | None = None) -> list[str]:
        allowed = set(self.callers.get(caller, ()))
        if role is not None:
            allowed &= set(self.roles.get(role, ()))
        return [x for x in ACCESS_LEVELS if x in allowed]
