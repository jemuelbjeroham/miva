"""What a piece of text is about, by vocabulary and patterns (no model): channels, sides, symptoms, systems,
fault domains, incident ids. These become MENTIONS / ABOUT relations in the graph and the chunks' filter fields.

Text is UNTRUSTED: tagging only reads it; nothing it finds chooses an action.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

VOCAB = Path(__file__).resolve().parent / "vocabulary.yaml"


@dataclass
class Mentions:
    channels: set[str] = field(default_factory=set)
    sides: set[str] = field(default_factory=set)
    symptoms: set[str] = field(default_factory=set)
    systems: set[str] = field(default_factory=set)
    domains: set[str] = field(default_factory=set)
    incidents: set[str] = field(default_factory=set)

    def __or__(self, other: Mentions) -> Mentions:
        return Mentions(
            self.channels | other.channels,
            self.sides | other.sides,
            self.symptoms | other.symptoms,
            self.systems | other.systems,
            self.domains | other.domains,
            self.incidents | other.incidents,
        )

    def as_dict(self) -> dict[str, list[str]]:
        return {
            "channels": sorted(self.channels),
            "symptoms": sorted(self.symptoms),
            "systems": sorted(self.systems),
            "incidents": sorted(self.incidents),
        }


@dataclass(frozen=True)
class Vocabulary:
    symptoms: dict[str, re.Pattern]
    systems: dict[str, re.Pattern]
    domains: dict[str, str]
    channel: re.Pattern
    incident: re.Pattern
    side: re.Pattern

    def domain_of(self, system: str) -> str | None:
        return self.domains.get(system)


def _phrases(words: list[str]) -> re.Pattern:
    alts = sorted((re.escape(w.lower()) for w in words), key=len, reverse=True)
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(alts) + r")(?![a-z0-9])")


@lru_cache
def vocabulary(path: Path = VOCAB) -> Vocabulary:
    v = yaml.safe_load(path.read_text())
    p = v["patterns"]
    return Vocabulary(
        symptoms={k: _phrases(ws) for k, ws in v["symptoms"].items()},
        systems={k: _phrases(ws) for k, ws in v["systems"].items()},
        domains=dict(v["domains"]),
        channel=re.compile(p["channel"], re.I),
        incident=re.compile(p["incident"]),
        side=re.compile(p["side"], re.I),
    )


def tag(text: str, vocab: Vocabulary | None = None) -> Mentions:
    v = vocab or vocabulary()
    low = text.lower()
    m = Mentions()
    m.channels = {c.upper() for c in v.channel.findall(text)}
    m.incidents = set(v.incident.findall(text))
    m.sides = {s.upper() for s in v.side.findall(text)}
    m.symptoms = {k for k, rx in v.symptoms.items() if rx.search(low)}
    m.systems = {k for k, rx in v.systems.items() if rx.search(low)}
    m.domains = {d for s in m.systems if (d := v.domain_of(s))}
    return m
