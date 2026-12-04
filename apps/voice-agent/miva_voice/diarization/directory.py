"""People directory (policies/people.yaml): maps Meet display names / emails / console seats to roles."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from miva_config.people import load_people


@dataclass(frozen=True, slots=True)
class Person:
    email: str
    display_name: str
    role: str
    aliases: tuple[str, ...] = ()


class PeopleDirectory:
    def __init__(self, people: list[Person], meeting_domain: str | None = None) -> None:
        self.meeting_domain = meeting_domain
        self._by_email = {p.email.lower(): p for p in people}
        self._by_name: dict[str, list[Person]] = {}
        for p in people:
            for n in (p.display_name, *p.aliases):
                self._by_name.setdefault(_norm(n), []).append(p)

    @classmethod
    def from_file(cls, path: Path) -> PeopleDirectory:
        data = load_people(Path(path))  # people.yaml + the untracked people.local.yaml (real people)
        people = [Person(p["email"], p["display_name"], p["role"], tuple(p.get("aliases", ()))) for p in data["people"]]
        return cls(people, data.get("meeting_domain"))

    def by_email(self, email: str) -> Person | None:
        return self._by_email.get(email.lower())

    def by_name(self, name: str) -> Person | None:
        """Unique match only: an ambiguous name resolves to nobody."""
        hits = self._by_name.get(_norm(name), [])
        return hits[0] if len(hits) == 1 else None


def _norm(name: str) -> str:
    return " ".join(name.lower().replace("(you)", "").split())
