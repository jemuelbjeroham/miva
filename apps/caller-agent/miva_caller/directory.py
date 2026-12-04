"""The phone directory: who has which number, and MIVA's own number (the one calls come from).

policies/phone_directory.yaml is PRIVATE (real numbers): .gitignore keeps it out of the public repo. The committed
template is policies/phone_directory.example.yaml. People are keyed by email, the identity people.yaml and
oncall.yaml use, so the rest of MIVA only ever names a person, never a number:

    caller_id: "+15550100000"          # MIVA's number (a Twilio number on the account); optional, see below
    people:
      - { email: lena@example.com, name: Lena, phone: "+15550100001" }

Without `caller_id` the caller agent uses the account's first voice-capable number. Numbers are written in E.164
(+country code, digits only; spaces and dashes are dropped). Logs and results show a person's name or a masked
number (`mask`), never a whole number.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from miva_observability import get_logger

log = get_logger(__name__)

E164 = re.compile(r"^\+[1-9]\d{6,14}$")
_SEPARATORS = re.compile(r"[\s().-]")


class DirectoryError(ValueError):
    """The directory file is malformed (a bad number, a duplicate email)."""


def normalise(phone: str) -> str:
    """'+44 7700-900123' -> '+447700900123'. Raises DirectoryError when it is not an E.164 number."""
    n = _SEPARATORS.sub("", str(phone))
    if not E164.match(n):
        raise DirectoryError(f"not an E.164 phone number (+country code and digits): {mask(n)}")
    return n


def mask(phone: str | None) -> str:
    """'+447700900123' -> '+44…123': enough to tell numbers apart in a log, not enough to dial."""
    if not phone:
        return "-"
    return f"{phone[:3]}…{phone[-3:]}" if len(phone) > 6 else "…"


@dataclass(frozen=True)
class Entry:
    email: str
    name: str
    phone: str


@dataclass
class PhoneDirectory:
    caller_id: str | None = None
    people: dict[str, Entry] = field(default_factory=dict)  # lower-cased email -> entry

    @classmethod
    def load(cls, path: Path) -> PhoneDirectory:
        """The directory at `path`; an empty one (nobody can be called) when the file does not exist."""
        path = Path(path)
        if not path.is_file():
            log.warning("phone directory not found: nobody can be called", extra={"file": path.name})
            return cls()
        data = yaml.safe_load(path.read_text()) or {}
        caller_id = normalise(data["caller_id"]) if data.get("caller_id") else None
        people: dict[str, Entry] = {}
        for row in data.get("people") or []:
            email = str(row.get("email", "")).strip().lower()
            if not email or "@" not in email:
                raise DirectoryError("every person needs an email")
            if email in people:
                raise DirectoryError(f"{email} is listed twice")
            people[email] = Entry(
                email=email, name=str(row.get("name") or email.split("@")[0]), phone=normalise(row["phone"])
            )
        log.info("phone directory loaded", extra={"people": len(people), "caller_id": bool(caller_id)})
        return cls(caller_id, people)

    def find(self, email: str) -> Entry | None:
        return self.people.get(email.strip().lower())


def set_caller_id(path: Path, number: str) -> None:
    """Write MIVA's number into the directory file, keeping its comments and people (CLI `number --buy`)."""
    number = normalise(number)
    path = Path(path)
    text = path.read_text() if path.is_file() else HEADER
    line = f'caller_id: "{number}"  # MIVA\'s own number (Twilio)'
    if re.search(r"(?m)^caller_id:.*$", text):
        text = re.sub(r"(?m)^caller_id:.*$", line, text, count=1)
    else:
        text = text.rstrip("\n") + "\n" + line + "\n"
    path.write_text(text)


HEADER = """# PRIVATE: real phone numbers. Not in git (.gitignore). Template: phone_directory.example.yaml
people: []
"""
