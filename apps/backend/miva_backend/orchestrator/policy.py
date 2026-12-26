"""Policy the controller acts on: what each severity sets in motion (severity.yaml) and who owns a fault
domain and gets invited (routing.yaml + people.yaml + roles.yaml). Deterministic tables, read once.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from miva_config.people import load_people
from miva_contracts import FaultDomain, Severity, Team
from miva_observability import get_logger

log = get_logger(__name__)

AlertLevel = Literal["critical", "warning"]


@dataclass(frozen=True)
class LevelPolicy:
    page: bool
    meet_bridge: bool
    alert: AlertLevel | None
    troubleshoot: bool
    execute: bool = False


@dataclass(frozen=True)
class Actions:
    """What the controller starts for one incident (in parallel)."""

    alert: AlertLevel | None
    bridge: bool
    troubleshoot: bool
    execute: bool = False  # the executor runs the plan (reads at once; actions wait for a person)
    page: bool = False  # the caller agent phones the on-call ladder (severity.yaml `page`)

    def branches(self) -> list[str]:
        return [
            n
            for n, on in (
                ("alert", self.alert is not None),
                ("meeting_manager", self.bridge),
                ("troubleshooting_agent", self.troubleshoot),
                ("caller_agent", self.page),
            )
            if on
        ]


@dataclass
class Policy:
    levels: dict[Severity, LevelPolicy]
    domain_team: dict[FaultDomain, Team]
    fallback_team: Team
    team_roles: dict[Team, list[str]]
    always_invite_roles: list[str]
    people: list[dict] = field(default_factory=list)

    @classmethod
    def load(cls, policy_dir: Path, *, local_people: bool = True) -> Policy:
        """`local_people=False`: only the committed people.yaml (evals and tests: results must not depend on
        who is in this machine's people.local.yaml)."""
        sev = yaml.safe_load((policy_dir / "severity.yaml").read_text())["levels"]
        routing = yaml.safe_load((policy_dir / "routing.yaml").read_text())
        # + people.local.yaml (untracked: real people)
        people = load_people(policy_dir / "people.yaml", include_local=local_people)["people"]
        levels = {
            Severity(k): LevelPolicy(
                page=bool(v.get("page")),
                meet_bridge=bool(v.get("meet_bridge")),
                alert=None if v.get("alert", "none") == "none" else v["alert"],
                troubleshoot=bool(v.get("troubleshoot", True)),
                execute=bool(v.get("execute", False)),
            )
            for k, v in sev.items()
        }
        log.info(
            "policy loaded",
            extra={"levels": len(levels), "fault_domains": len(routing["fault_domains"]), "people": len(people)},
        )
        return cls(
            levels=levels,
            domain_team={FaultDomain(k): Team(v["team"]) for k, v in routing["fault_domains"].items()},
            fallback_team=Team(routing["fallback_team"]),
            team_roles={Team(k): list(v) for k, v in routing.get("team_roles", {}).items()},
            always_invite_roles=list(routing.get("always_invite_roles", [])),
            people=people,
        )

    def actions(self, severity: Severity) -> Actions:
        lv = self.levels[severity]
        return Actions(
            alert=lv.alert, bridge=lv.meet_bridge, troubleshoot=lv.troubleshoot, execute=lv.execute, page=lv.page
        )

    def team_for(self, domain: FaultDomain | None) -> Team:
        return self.domain_team.get(domain, self.fallback_team) if domain else self.fallback_team

    def invitees(self, team: Team, severity: Severity) -> list[str]:
        """Bridge invite list: the owning team's roles, plus shift leads for SEV1/SEV2. Never chosen by a model."""
        roles = set(self.team_roles.get(team, []))
        if severity in (Severity.SEV1, Severity.SEV2):
            roles |= set(self.always_invite_roles)
        return sorted({p["email"] for p in self.people if p.get("role") in roles and p.get("email")})

    def describe(self, emails: list[str]) -> list[str]:
        """Invitees as "Name (role)" for MIVA to say on the bridge; an address not in the directory is counted,
        never read out."""
        by_email = {p["email"]: p for p in self.people if p.get("email")}
        known = [by_email[e] for e in emails if e in by_email]
        out = [f"{p.get('name') or 'someone'} ({str(p.get('role', 'invitee')).replace('_', ' ')})" for p in known]
        if unknown := len(emails) - len(known):
            out.append(f"{unknown} other invitee{'s' if unknown > 1 else ''}")
        return out
