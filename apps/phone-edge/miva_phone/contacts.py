"""The contacts cache: the phone's phonebook as last pulled (refresh_contacts), kept in one owner-only JSON file so
lookups need no Bluetooth round trip. Name lookup: exact name, else every word a prefix of a name word, else close
spellings. Several matches are returned as they are; the caller asks which one, it never guesses."""

from __future__ import annotations

import difflib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from miva_contracts.phone import Contact, clean_number, normalise_number


def _tail(number: str | None) -> str | None:
    digits = "".join(ch for ch in clean_number(normalise_number(number)) if ch.isdigit()) if number else ""
    return digits[-10:] if len(digits) >= 7 else None


def _words(s: str) -> list[str]:
    return s.casefold().split()


class ContactBook:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.contacts: list[Contact] = []
        self.refreshed_at: datetime | None = None

    def load(self) -> ContactBook:
        if self.path.exists():
            data = json.loads(self.path.read_text("utf-8"))
            self.contacts = [Contact.model_validate(c) for c in data.get("contacts", [])]
            at = data.get("refreshed_at")
            self.refreshed_at = datetime.fromisoformat(at) if at else None
        return self

    def replace(self, contacts: list[Contact], at: datetime | None = None) -> None:
        self.contacts, self.refreshed_at = contacts, at or datetime.now(UTC)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        payload = {"refreshed_at": self.refreshed_at.isoformat(), "contacts": [c.model_dump() for c in contacts]}
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # personal data: owner-only
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        tmp.replace(self.path)

    def name_of(self, number: str | None) -> str | None:
        """The contact a number belongs to (compared on the last 10 digits), or None."""
        key = _tail(number)
        if not key:
            return None
        for c in self.contacts:
            if any(_tail(n.number) == key for n in c.numbers):
                return c.name
        return None

    def find(self, query: str, limit: int = 5) -> list[Contact]:
        q = " ".join(_words(query))
        if not q:
            return []
        exact = [c for c in self.contacts if " ".join(_words(c.name)) == q]
        if exact:
            return exact[:limit]
        qw = q.split()
        prefix = [c for c in self.contacts if all(any(w.startswith(x) for w in _words(c.name)) for x in qw)]
        if prefix:
            return prefix[:limit]
        names = {" ".join(_words(c.name)): c for c in self.contacts}
        close = difflib.get_close_matches(q, list(names), n=limit, cutoff=0.75)
        return [names[n] for n in close]
