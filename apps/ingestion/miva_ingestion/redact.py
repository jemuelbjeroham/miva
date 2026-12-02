"""Strip personal data and secrets from text before it is embedded or stored (documents and tickets are untrusted
and may carry contact details or pasted credentials). Counts are logged, never the values."""

from __future__ import annotations

import re

_RULES: list[tuple[str, re.Pattern, str]] = [
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[email]"),
    (
        "secret",
        re.compile(
            r"\b(?:AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abp]-[A-Za-z0-9-]{10,})"
        ),
        "[secret]",
    ),
    ("password", re.compile(r"(?i)\b(password|passwd|pwd|token|api[_ -]?key)\s*[:=]\s*\S+"), r"\1: [secret]"),
    # phone shapes only (+44 20 7946 0000, (020) 7946 0000, 212-555-0142, 555-0142), not plain numbers in tables
    (
        "phone",
        re.compile(
            r"(?<![\w+])(?:\+\d{1,3}(?:[\s-]\d{1,4}){2,4}|\(\d{2,4}\)\s?\d{3,4}[\s-]\d{3,4}|\d{3}-\d{3}-\d{4}|555-\d{4})(?!\w)"
        ),
        "[phone]",
    ),
]


def redact(text: str) -> tuple[str, dict[str, int]]:
    counts: dict[str, int] = {}
    for name, rx, repl in _RULES:
        text, n = rx.subn(repl, text)
        if n:
            counts[name] = n
    return text, counts
