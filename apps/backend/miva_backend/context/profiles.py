"""Which live context each user-facing agent may get, and when (policies/context_profiles.yaml). Deny by default:
a section an audience's `allowed` list does not name is never sent to it."""

from __future__ import annotations

from pathlib import Path

import yaml
from miva_contracts.context import ContextAudience
from pydantic import BaseModel, ConfigDict, Field

SECTIONS = frozenset(
    {"summary", "incidents", "incident", "channel", "approvals", "bridges", "channels", "kpis", "trend", "activity",
     "notices"}
)  # fmt: skip


class ContextProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed: list[str] = Field(default_factory=list)
    always: list[str] = Field(default_factory=list)
    on_screen: dict[str, list[str]] = Field(default_factory=dict)  # widget / view name -> sections
    on_mention: dict[str, list[str]] = Field(default_factory=dict)  # section -> words in the person's message
    focus: list[str] = Field(default_factory=list)  # detail sections: incident, channel
    budget_chars: int = 9000

    def permits(self, section: str) -> bool:
        return section.split(":", 1)[0] in self.allowed


def load_profiles(policy_dir: Path) -> dict[ContextAudience, ContextProfile]:
    raw = yaml.safe_load((Path(policy_dir) / "context_profiles.yaml").read_text()) or {}
    out: dict[ContextAudience, ContextProfile] = {}
    for audience, body in raw.items():
        p = ContextProfile.model_validate(body or {})
        named = {*p.allowed, *p.always, *p.focus, *p.on_mention, *(s for v in p.on_screen.values() for s in v)}
        unknown = named - SECTIONS
        if unknown:
            raise ValueError(f"context_profiles.yaml {audience}: unknown sections {sorted(unknown)}")
        out[audience] = p
    return out
