"""vCard 2.1 / 3.0 parsing for PBAP pulls: names, numbers with labels, and the call-history timestamp
(X-IRMC-CALL-DATETIME;MISSED|DIALED|RECEIVED). Tolerant: phones differ; anything unreadable is skipped."""

from __future__ import annotations

import quopri
import re
from dataclasses import dataclass, field
from datetime import datetime

from miva_contracts.phone import CallHistoryEntry, Contact, ContactNumber, normalise_number

_LABELS = {"CELL": "mobile", "MOBILE": "mobile", "HOME": "home", "WORK": "work"}
_KINDS = {"MISSED": "missed", "DIALED": "dialed", "RECEIVED": "received"}


@dataclass
class Card:
    name: str | None = None
    numbers: list[ContactNumber] = field(default_factory=list)
    call_kind: str | None = None
    call_at: datetime | None = None


def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif lines and lines[-1].endswith("=") and "QUOTED-PRINTABLE" in lines[-1].upper().split(":", 1)[0]:
            lines[-1] = lines[-1][:-1] + raw  # quoted-printable soft line break
        else:
            lines.append(raw)
    return [x for x in lines if x.strip()]


def _value(params: list[str], value: str) -> str:
    upper = [p.upper() for p in params]
    if "ENCODING=QUOTED-PRINTABLE" in upper or "QUOTED-PRINTABLE" in upper:
        value = quopri.decodestring(value.encode("latin-1", "replace")).decode("utf-8", "replace")
    return value.replace("\\,", ",").replace("\\;", ";").strip()


def _label(params: list[str]) -> str:
    for p in params:
        for t in re.split(r"[=,]", p.upper()):
            if t in _LABELS:
                return _LABELS[t]
    return "other"


def _when(value: str) -> datetime | None:
    v = value.strip().rstrip("Z")
    for fmt in ("%Y%m%dT%H%M%S", "%Y%m%dT%H%M"):
        try:
            return datetime.strptime(v, fmt)
        except ValueError:
            continue
    return None


def parse(text: str) -> list[Card]:
    cards: list[Card] = []
    cur: Card | None = None
    for line in _unfold(text):
        head, sep, value = line.partition(":")
        if not sep:
            continue
        name, *params = head.split(";")
        name = name.upper().split(".")[-1]  # item1.TEL -> TEL
        if name == "BEGIN" and value.strip().upper() == "VCARD":
            cur = Card()
        elif name == "END" and cur is not None:
            cards.append(cur)
            cur = None
        elif cur is None:
            continue
        elif name == "FN":
            cur.name = _value(params, value) or cur.name
        elif name == "N" and not cur.name:
            parts = [p for p in _value(params, value).split(";") if p]
            cur.name = " ".join(reversed(parts[:2])) if parts else None
        elif name == "TEL":
            number = normalise_number(_value(params, value))
            if number and not any(n.number == number for n in cur.numbers):
                cur.numbers.append(ContactNumber(number=number, label=_label(params)))
        elif name == "X-IRMC-CALL-DATETIME":
            kinds = [_KINDS[t] for p in params for t in re.split(r"[=,]", p.upper()) if t in _KINDS]
            cur.call_kind = kinds[0] if kinds else "unknown"
            cur.call_at = _when(value)
    return cards


def contacts(text: str) -> list[Contact]:
    """Phonebook cards with a name and at least one number, merged by name, sorted by name."""
    by_name: dict[str, Contact] = {}
    for c in parse(text):
        if not c.name or not c.numbers:
            continue
        have = by_name.setdefault(c.name.casefold(), Contact(name=c.name))
        have.numbers += [n for n in c.numbers if all(n.number != h.number for h in have.numbers)]
    return sorted(by_name.values(), key=lambda c: c.name.casefold())


def history(text: str, default_kind: str) -> list[CallHistoryEntry]:
    """Call-history cards, newest first (cards without a time keep the phone's order, after the timed ones)."""
    out = [
        CallHistoryEntry(
            kind=(c.call_kind if c.call_kind not in (None, "unknown") else default_kind),  # type: ignore[arg-type]
            name=c.name,
            number=c.numbers[0].number if c.numbers else None,
            at=c.call_at,
        )
        for c in parse(text)
    ]
    timed = sorted((e for e in out if e.at), key=lambda e: e.at, reverse=True)  # type: ignore[arg-type,return-value]
    return timed + [e for e in out if not e.at]
